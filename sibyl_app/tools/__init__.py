"""What a bot can do besides talking. The model asks for a tool by writing a tag on its own line, like [search: weather in
edmonton]. Tags work with every provider, local models included, where real function calling is patchy."""
import re

# one tag: [name: value] (or with () / {} / <>; models mix them up)
TAG = re.compile(r"[\[({<]\s*(gif|ui|search|browse|email|inbox|mail|remember|forget|react|report|edit|schedule|unschedule|voice|quiet)\s*[:=]\s*([^\])}>\n]{0,1500})[\])}>]", re.I)

# computer mode tags. Commands and file contents are full of brackets, quotes and newlines, so these don't use TAG:
#   [run]                    [write: path]                one line instead:   [run: ls -la]
#   any shell, many lines    the file's content                               [write: path | content]
#   [/run]                   [/write]                                         [read: path]  [clone: url]  [host: dir]
#                                                                             [pr: owner/repo | title | body]
#   [browser] ... [/browser] a Playwright script, or one line [browser: https://address];  [attach: /work/shot.png] sends a file to the chat
#   hosting: [host: path | name] (name optional)   [sites] lists what's online   [unhost: name] takes one down
COMPUTER = ("run", "write", "read", "clone", "host", "pr", "push", "sites", "unhost", "browser", "attach")
BLOCK = re.compile(r"^[ \t]*\[(run|write|browser)(?::[ \t]*([^\]\n]*))?\][ \t]*\n(.*?)\n?[ \t]*\[/\1\][ \t]*$", re.I | re.S | re.M)
# a block opener whose closing tag never came: [run] / [browser] alone, or [write: path] without a | (those with one are one-line tags)
UNCLOSED = re.compile(r"^[ \t]*\[(?:run|browser|write:[^\]\n|]*)\][ \t]*\n.*\Z", re.I | re.S | re.M)
LINE = re.compile(r"^[ \t]*\[(run|write|read|clone|host|pr|push|unhost|sites|browser|attach)[ \t]*:[ \t]*(.+)\][ \t]*$", re.I | re.M)
SITES = re.compile(r"^[ \t]*\[sites\][ \t]*$", re.I | re.M)  # [sites] needs no value
# [skip] alone on a line: it chose to send nothing (the line itself goes with the other leftovers)
SKIP = re.compile(r"^[ \t]*[\[({<]\s*(?:skip|no ?reply|ignore|silence)\s*[\])}>][ \t]*$", re.I | re.M)
FENCE = re.compile(r"\A[ \t]*```[^\n]*\n(.*?)\n?```\s*\Z", re.S)

# what a small model leaves when it gets a tag wrong: a line that is only [something], an unclosed [ui: ..., or the
# tag word without its brackets ("ui: button - ...")
LEFTOVER = re.compile(r"^\s*(?:\[[^\]\n]*\]?\s*|[\[({<]?\s*(?:gif|ui|search|browse|email|inbox|remember|forget|report|edit|schedule|unschedule|voice|quiet)\s*[:=].*|[\[({<]\s*(?:react|run|write|read|clone|host|pr|push|unhost|sites|browser|attach)\s*[:=].*)$", re.I)


def _body(text):
    """a block's content, without the code fence a model sometimes wraps it in"""
    m = FENCE.match(text)
    return m.group(1) if m else text


def _computer(text):
    """computer tags -> [(name, value, start, end)]. A write's value is 'path | content', a run's is the command."""
    out, taken = [], []
    for m in BLOCK.finditer(text):
        name, arg, body = m.group(1).lower(), (m.group(2) or "").strip(), _body(m.group(3))
        out.append((name, f"{arg} | {body}" if name == "write" else (body.strip() or arg), m.start(), m.end()))
        taken.append((m.start(), m.end()))
    for m in LINE.finditer(text):
        name, value = m.group(1).lower(), m.group(2).strip()
        if any(a <= m.start() < b for a, b in taken) or (name == "write" and "|" not in value):
            continue
        out.append((name, value, m.start(), m.end()))
    for m in SITES.finditer(text):
        if not any(a <= m.start() < b for a, b in taken):
            out.append(("sites", "", m.start(), m.end()))
    return out


def find(text):
    """-> [(name, value, start, end)] in the order written"""
    text = str(text or "")
    blanked = BLOCK.sub(lambda m: " " * len(m.group(0)), text)  # a [search: x] inside code isn't a tag
    found = [(m.group(1).lower(), m.group(2).strip(), m.start(), m.end()) for m in TAG.finditer(blanked)]
    return sorted(found + _computer(text), key=lambda t: t[2])


def skipped(text):
    """True when the model wrote [skip]: no message goes out (a reaction still may)"""
    return bool(SKIP.search(BLOCK.sub("", str(text or ""))))


def split_write(value):
    """'path | content' -> (path, content)"""
    path, _, content = value.partition("|")
    return path.strip(), content[1:] if content.startswith(" ") else content


def split_host(value):
    """'path | name' -> (path, name or '')"""
    path, _, name = str(value or "").partition("|")
    return path.strip(), name.strip()


def split_push(value):
    """'path | repo-name | description' -> (path, name, description)"""
    parts = [p.strip() for p in str(value or "").split("|", 2)] + ["", ""]
    return parts[0], parts[1], parts[2]


def split_pr(value):
    """'owner/repo | title | body' -> (repo, title, body)"""
    parts = [p.strip() for p in value.split("|", 2)] + ["", ""]
    return parts[0], parts[1], parts[2]


def _cut(pattern, text, wanted):
    """remove the matches `wanted` says to, with the line break after each so no empty line is left behind"""
    out, pos = [], 0
    for m in pattern.finditer(text):
        if not wanted(m):
            continue
        out.append(text[pos:m.start()])
        pos = m.end() + (1 if text[m.end():m.end() + 1] == chr(10) else 0)
    return "".join(out) + text[pos:]


def strip(text, names=None):
    """the text without its tags (all, or only `names`)"""
    text = str(text or "")
    if names is None or set(names) & set(COMPUTER):
        def wanted(m):
            return names is None or m.group(1).lower() in names
        text = _cut(BLOCK, text, wanted)
        if names is None:
            text = UNCLOSED.sub("", text)  # a block that never closed: its content isn't chat either
        text = _cut(LINE, text, wanted)

    def drop(m):
        return "" if names is None or m.group(1).lower() in names else m.group(0)
    out = TAG.sub(drop, text)
    if names is None:
        out = "\n".join(line for line in out.split("\n") if not LEFTOVER.match(line))
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"\n{3,}", "\n\n", out)).strip()
