"""What a bot can do besides talking. The model asks for a tool by writing a tag on its own line, like [search: weather in
edmonton]. Tags work with every provider, local models included, where real function calling is patchy."""
import re

# one tag: [name: value] (or with () / {} / <>; models mix them up)
TAG = re.compile(r"[\[({<]\s*(gif|ui|search|browse|email|remember|forget)\s*[:=]\s*([^\])}>\n]{0,1500})[\])}>]", re.I)


# what a small model leaves when it gets a tag wrong: a line that is only [something], an unclosed [ui: ..., or the
# tag word without its brackets ("ui: button - ...")
LEFTOVER = re.compile(r"^\s*(?:\[[^\]\n]*\]?\s*|[\[({<]?\s*(?:gif|ui|search|browse|email|remember|forget)\s*[:=].*)$", re.I)


def find(text):
    """-> [(name, value, start, end)]"""
    return [(m.group(1).lower(), m.group(2).strip(), m.start(), m.end()) for m in TAG.finditer(str(text or ""))]


def strip(text, names=None):
    """the text without its tags (all, or only `names`)"""
    def drop(m):
        return "" if names is None or m.group(1).lower() in names else m.group(0)
    out = TAG.sub(drop, str(text or ""))
    if names is None:
        out = "\n".join(line for line in out.split("\n") if not LEFTOVER.match(line))
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"\n{3,}", "\n\n", out)).strip()
