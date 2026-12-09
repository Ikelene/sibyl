"""Files people send with a message: pictures go to a model that can see, text / code / logs / PDFs are read and shown to the
model under the message, anything else is named so it at least knows a file was there.

Every platform hands over its attachments as Attachment(name, mime, size, fetch), where fetch(limit) downloads at most
`limit` bytes. Files on the message it was replied to count too (marked as such)."""
import base64
import io
import logging
import os
from dataclasses import dataclass
from typing import Awaitable, Callable

log = logging.getLogger("sibyl.files")

MAX_FILES = 5            # per message (and as many again from the message it replies to)
MAX_IMAGE = 8_000_000
MAX_DOWNLOAD = 3_000_000  # text and PDFs bigger than this are only named
MAX_CHARS = 12_000       # of one file shown to the model
MAX_TOTAL = 24_000       # of all files in one message
MAX_PAGES = 40           # of a PDF

TEXT_MIMES = ("application/json", "application/xml", "application/javascript", "application/x-javascript", "application/x-sh",
              "application/x-yaml", "application/yaml", "application/toml", "application/x-python", "application/sql",
              "application/x-httpd-php", "application/csv", "application/x-ndjson", "application/ld+json", "application/x-subrip")
TEXT_EXTS = {
    "txt", "md", "markdown", "rst", "log", "csv", "tsv", "json", "jsonl", "ndjson", "yaml", "yml", "toml", "ini", "cfg", "conf", "env",
    "xml", "html", "htm", "css", "scss", "sass", "less", "svg", "js", "mjs", "cjs", "ts", "tsx", "jsx", "vue", "svelte", "py", "pyw",
    "rb", "php", "java", "kt", "kts", "scala", "go", "rs", "c", "h", "cc", "cpp", "hpp", "cxx", "cs", "fs", "swift", "m", "mm",
    "dart", "lua", "pl", "pm", "r", "jl", "sh", "bash", "zsh", "fish", "ps1", "psm1", "bat", "cmd", "sql", "graphql", "gql",
    "proto", "gradle", "cmake", "make", "mk", "dockerfile", "tf", "hcl", "nix", "ex", "exs", "erl", "hs", "elm", "clj", "lisp",
    "scm", "zig", "v", "sv", "vhd", "asm", "s", "gd", "gdscript", "tscn", "tres", "cfg", "properties", "srt", "vtt", "diff", "patch",
    "lock", "gitignore", "editorconfig", "sb3json", "ipynb", "tex", "bib", "org", "adoc", "ics", "vcf", "nfo",
}


@dataclass
class Attachment:
    name: str
    mime: str
    size: int
    fetch: Callable[[int], Awaitable[bytes]]  # fetch(limit) -> bytes
    replied: bool = False                     # on the message it was replied to, not the new one


def _ext(name):
    base = os.path.basename(str(name or "")).lower()
    if base in ("dockerfile", "makefile", "gemfile", "procfile", "license", "readme"):
        return base if base != "makefile" else "make"
    return base.rsplit(".", 1)[-1] if "." in base else ""


def kind_of(name, mime):
    """'image' | 'pdf' | 'text' | 'other'"""
    mime = str(mime or "").split(";")[0].strip().lower()
    ext = _ext(name)
    if mime.startswith("image/") and mime != "image/svg+xml":
        return "image"
    if mime == "application/pdf" or ext == "pdf":
        return "pdf"
    if mime.startswith("text/") or mime in TEXT_MIMES or ext in TEXT_EXTS or mime.endswith(("+json", "+xml")):
        return "text"
    return "other"


def decode(data):
    """bytes -> text, or None when it's really binary"""
    if b"\x00" in data[:8192]:
        return None
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def pdf_text(data):
    """the text of a PDF (its first MAX_PAGES pages) -> (text, pages, total pages)"""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages = reader.pages
    out = []
    for i, page in enumerate(pages):
        if i >= MAX_PAGES:
            break
        try:
            out.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - one bad page shouldn't lose the rest
            out.append("")
    return "\n\n".join(t.strip() for t in out if t.strip()), min(len(pages), MAX_PAGES), len(pages)


def image_mime(data, fallback="image/png"):
    """a picture's real type from its first bytes (some platforms don't say)"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return fallback if str(fallback).startswith("image/") else "image/png"


def _size(n):
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, n // 1000)} KB"


def _cut(text, room):
    text = text.replace("\r\n", "\n").strip()
    if len(text) <= room:
        return text, False
    return text[:room].rsplit("\n", 1)[0] if "\n" in text[room // 2:room] else text[:room], True


async def read(turn, attachments, images=True):
    """read what was attached: pictures into turn.images, everything else into turn.extra['files'] (a block of text the
    brain puts under the message) and turn.extra['file_names'] (for the history)."""
    blocks, names, room = [], [], MAX_TOTAL
    seen_new = seen_replied = 0
    skipped = []
    for a in attachments:
        if a.replied:
            if seen_replied >= MAX_FILES:
                skipped.append(a.name)
                continue
            seen_replied += 1
        else:
            if seen_new >= MAX_FILES:
                skipped.append(a.name)
                continue
            seen_new += 1
        where = " (on the message they replied to)" if a.replied else ""
        kind = kind_of(a.name, a.mime)
        names.append(a.name)
        try:
            if kind == "image":
                if not images or (a.size and a.size > MAX_IMAGE):
                    blocks.append(f"[picture {a.name}{where}: you can't see this one]")
                    continue
                data = await a.fetch(MAX_IMAGE)
                mime = image_mime(data, a.mime.split(";")[0])
                turn.images.append((mime, base64.b64encode(data).decode()))
                if a.replied:
                    blocks.append(f"[picture {a.name}{where}: it's in the pictures you can see]")
                continue
            if kind == "other" or (a.size and a.size > MAX_DOWNLOAD) or room < 500:
                why = "too big to read" if a.size and a.size > MAX_DOWNLOAD else \
                    "no room left to read it" if room < 500 and kind != "other" else "a kind of file you can't open"
                blocks.append(f"[file {a.name}{where}, {a.mime or 'unknown type'}, {_size(a.size or 0)}: {why}]")
                continue
            data = await a.fetch(MAX_DOWNLOAD)
            if kind == "pdf":
                text, read_pages, total = pdf_text(data)
                head = f"[PDF {a.name}{where}, {total} pages" + (f", the first {read_pages} read" if total > read_pages else "") + "]"
                if not text.strip():
                    blocks.append(head[:-1] + ": no text in it (scanned pages?)]")
                    continue
            else:
                text = decode(data)
                if text is None:
                    blocks.append(f"[file {a.name}{where}, {_size(len(data))}: binary, can't be read as text]")
                    continue
                head = f"[file {a.name}{where}, {_size(len(data))}]"
            body, cut = _cut(text, min(MAX_CHARS, room))
            room -= len(body)
            blocks.append(f"{head}\n```\n{body}\n```" + ("\n(cut off here, the rest wasn't shown to you)" if cut else ""))
        except Exception as e:  # noqa: BLE001
            log.info("couldn't read %s: %s", a.name, e)
            blocks.append(f"[file {a.name}{where}: couldn't be downloaded]")
    if skipped:
        blocks.append(f"[{len(skipped)} more file{'s' if len(skipped) > 1 else ''} not read: {', '.join(skipped[:10])}]")
    if blocks:
        turn.extra["files"] = "\n\n".join(blocks)
    if names:
        turn.extra["file_names"] = names
    return turn
