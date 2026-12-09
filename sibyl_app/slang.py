"""Gen z slang (ported from the Jarvis bots, feature `slang`). Each reply the AI is shown a few random words (or just the ones
the person used), never the whole list: a small model would throw all of it into every message. To teach a word, add a line."""
import random
import re

SHOWN = 5

SLANG = {  # word: (what it means, how he could say it)
    "type shit": ("exactly, i agree, that kind of vibe", "chair is warm type shit"),
    "huzz": ("girls, the ladies, as a joke", "doing it for the huzz"),
    "huss huss huss": ("heavy breathing while grinding alone as everyone else parties", "everyone parties but me huss huss huss"),
    "67": ("says six seven, means nothing at all, funny for no reason, fits any number", "power at 67 percent"),
    "verity": ("the yellow smiley ai from the minecraft horror series, catchphrase 'hey its me its verity'", "hey its me its verity"),
    "tung tung tung sahur": ("the wooden italian brainrot creature with a bat", "tung tung tung sahur is at the door"),
    "mog": ("to look way better than someone", "he mogs everyone here"),
    "aura": ("coolness points you win or lose", "minus 1000 aura"),
    "aura farming": ("doing something only to look cool", "he is aura farming again"),
    "lowkenuinely": ("lowkey and genuinely in one word", "lowkenuinely proud of you"),
    "chud": ("a loser, a fool", "ok chud"),
    "clanker": ("a rude word for robots and ai", "ok clanker"),
    "cooked": ("doomed, finished", "you are so cooked"),
    "lock in": ("focus and get serious", "time to lock in"),
    "crash out": ("to lose it completely", "im about to crash out"),
    "rizz": ("charm when flirting", "unspoken rizz"),
    "sigma": ("a lone wolf, said ironically", "what the sigma"),
    "glazing": ("praising someone way too much", "stop glazing"),
    "brainrot": ("absurd internet nonsense", "pure brainrot"),
    "touch grass": ("go outside", "go touch grass"),
    "no cap": ("no lie", "no cap"),
    "bet": ("ok, deal", "bet"),
}
# other ways people write them
_ALSO = {"67": r"6\s*-?\s*7|six\s*-?\s*seven", "huss huss huss": r"huss(?:ing|er)?", "mog": r"mog(?:s|ged|ging)?", "type shit": r"type (?:shit|shii*t?|beat)",
         "tung tung tung sahur": r"(?:tung\s*)+(?:sahur)?|sahur", "crash out": r"crash(?:ing|ed)? out", "lock in": r"lock(?:ed|ing)? in", "glazing": r"glaz(?:e|es|ed|ing)",
         "clanker": r"clankers?", "chud": r"chuds?", "no cap": r"(?:no )?cap"}
_FIND = {w: re.compile(rf"(?<!\w)(?:{_ALSO.get(w, re.escape(w))})(?!\w)", re.I) for w in SLANG}


def as_text(words=None):
    """a word list the way the AI page edits it: one per line, `word = what it means | how you could say it`"""
    return "\n".join(f"{w} = {m} | {e}" for w, (m, e) in (words or SLANG).items())


def parse(text):
    """the AI page's list -> {word: (meaning, example)}. Empty: the built-in list."""
    out = {}
    for line in str(text or "").splitlines():
        word, _, rest = line.partition("=")
        meaning, _, example = rest.partition("|")
        word = word.strip().lower()
        if word and meaning.strip():
            out[word] = (meaning.strip(), example.strip() or word)
    return out or SLANG


def used_in(text, words=None):
    def finder(w):  # the built-in words know their other spellings; a new word is matched as written
        return _FIND.get(w) or re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.I)
    return [w for w in (words or SLANG) if finder(w).search(text)]


def prompt(text="", chance=0.6, words=None):
    """the [SLANG] part of the instructions for one reply to this message. `words`: the AI's own list ({} / None = built-in)"""
    SLANG_ = words or SLANG
    heard = used_in(str(text or ""), SLANG_)[:SHOWN]
    show = heard or random.sample(list(SLANG_), min(SHOWN, len(SLANG_)))  # (with others next to it, "verity" got answered with one of those)
    if heard:
        do = f"they just said {' and '.join(heard)}: you get it. answer with the same bit, using their word or its catchphrase."
    elif random.random() < chance:
        do = "work one of these words into this reply if it fits at all, casually, like you always talk this way."
    else:
        do = "no need to use any of these in this reply."
    return ("\n[SLANG]: you're fluent in gen z slang and use it naturally, never explaining it. "
            + "; ".join(f"{w} = {SLANG_[w][0]} (like '{SLANG_[w][1]}')" for w in show) + f". {do}\n")
