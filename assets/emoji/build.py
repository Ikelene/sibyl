"""Writes the status-line emojis: one SVG per tool kind (sibyl_<kind>.svg) and a 128 px PNG of each, plus contact.png, a
sheet of them all at emoji size on Discord's dark and light backgrounds.

    python assets/emoji/build.py            (SVGs + PNGs + contact sheet)
    python assets/emoji/build.py --svg      (SVGs only)

PNGs are rendered with a headless Chromium browser (Edge on Windows, chromium / google-chrome elsewhere; set SIBYL_BROWSER to
pick one). Square tiles, square corners, white glyphs drawn with a 10/128 mitred stroke: readable at 20-24 px.

Every kind but done and failed also gets an animated sibyl_<kind>_go.gif, shown while that task is still running (a
spinning globe while it browses, a blinking cursor while it runs a command...). ANIM draws one frame for a time t in
[0, 1); the frames are rendered the same way and put together with Pillow (pip install pillow, only needed here)."""
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

# tile colours: (top-left, bottom-right). Web tools green, memory mint, talking sky, computer dark, status by meaning.
GREEN = ("#46C474", "#1F8A47")
MINT = ("#4CC7A8", "#1F8A72")
SKY = ("#7CA3C2", "#456D8C")
DARK = ("#1E4A30", "#0C2014")
RED = ("#D2665C", "#A03A32")



def _stroke(colour, width):
    return f'stroke="{colour}" stroke-width="{width}" fill="none" stroke-linecap="square" stroke-linejoin="miter"'


W = _stroke("#FFFFFF", 10)
G = _stroke("#8FEAAE", 10)  # glyphs on the dark tile
WF = 'fill="#FFFFFF"'
GF = 'fill="#8FEAAE"'

ICONS = {
    "search": (GREEN, f'<circle cx="57" cy="57" r="22" {W}/><path d="M74 74L94 94" {_stroke("#FFFFFF", 14)}/>'),
    "browse": (GREEN, f'<circle cx="64" cy="64" r="32" {W}/><ellipse cx="64" cy="64" rx="13" ry="32" {_stroke("#FFFFFF", 8)}/>'
                      f'<path d="M34 64H94" {_stroke("#FFFFFF", 8)}/>'),
    "email": (SKY, f'<rect x="30" y="40" width="68" height="48" {W}/><path d="M32 44L64 68L96 44" {W}/>'),
    "remember": (MINT, f'<path d="M38 28H90V102L64 84L38 102Z" {W}/><path d="M64 44V68M52 56H76" {_stroke("#FFFFFF", 9)}/>'),
    "forget": (MINT, f'<path d="M38 28H90V102L64 84L38 102Z" {W}/><path d="M53 45L75 67M75 45L53 67" {_stroke("#FFFFFF", 9)}/>'),
    "ui": (SKY, f'<rect x="28" y="32" width="72" height="64" {W}/><path d="M28 52H100" {W}/>'
                f'<rect x="40" y="64" width="22" height="20" {WF}/><rect x="70" y="64" width="18" height="20" {WF} fill-opacity=".55"/>'),
    "gif": (SKY, f'<rect x="28" y="36" width="72" height="56" {W}/><path d="M56 50L80 64L56 78Z" {WF}/>'),
    "computer_run": (DARK, f'<path d="M34 42L56 64L34 86" {G}/><path d="M66 88H96" {G}/>'),
    "computer_write": (DARK, f'<path d="M36 92L40 74L78 36L92 50L54 88Z" {_stroke("#8FEAAE", 9)}/><path d="M70 44L84 58" {_stroke("#8FEAAE", 9)}/>'),
    "computer_read": (DARK, f'<path d="M38 26H74L90 42V102H38Z" {_stroke("#8FEAAE", 9)}/>'
                            f'<path d="M52 58H76M52 72H76M52 86H66" {_stroke("#8FEAAE", 8)}/>'),
    "computer_clone": (DARK, f'<rect x="46" y="46" width="52" height="52" {G}/><path d="M30 80V30H80" {G}/>'),
    "computer_host": (DARK, f'<rect x="30" y="30" width="68" height="28" {G}/><rect x="30" y="70" width="68" height="28" {G}/>'
                            f'<rect x="42" y="40" width="9" height="9" {GF}/><rect x="42" y="80" width="9" height="9" {GF}/>'),
    "computer_pr": (DARK, f'<circle cx="40" cy="36" r="10" {_stroke("#8FEAAE", 8)}/><circle cx="40" cy="92" r="10" {_stroke("#8FEAAE", 8)}/>'
                          f'<circle cx="88" cy="92" r="10" {_stroke("#8FEAAE", 8)}/><path d="M40 46V82" {_stroke("#8FEAAE", 8)}/>'
                          f'<path d="M62 36H88V82" {_stroke("#8FEAAE", 8)}/><path d="M72 24L60 36L72 48" {_stroke("#8FEAAE", 8)}/>'),
    "computer_push": (DARK, f'<path d="M64 92V34" {G}/><path d="M42 56L64 34L86 56" {G}/><path d="M32 102H96" {G}/>'),
    "computer_sites": (DARK, f'<rect x="28" y="28" width="72" height="72" {G}/><path d="M28 50H100" {G}/><path d="M52 50V100" {G}/>'),
    "computer_unhost": (DARK, f'<rect x="30" y="24" width="68" height="28" {G}/><rect x="42" y="34" width="9" height="9" {GF}/>'
                              f'<path d="M50 72L78 100M78 72L50 100" {_stroke("#8FEAAE", 11)}/>'),
    "computer_browser": (DARK, f'<rect x="24" y="30" width="80" height="68" {G}/><path d="M24 50H104" {G}/>'
                               f'<rect x="33" y="37" width="7" height="7" {GF}/><path d="M56 60L86 72L72 76L66 92Z" {GF}/>'),
    "computer_attach": (DARK, f'<path d="M82 46V84A18 18 0 0 1 46 84V40A11 11 0 0 1 68 40V82A4 4 0 0 1 60 82V50" '
                              f'{_stroke("#8FEAAE", 8).replace("square", "butt")}/>'),
    "inbox": (SKY, f'<path d="M26 70L40 34H88L102 70V96H26Z" {W}/><path d="M26 70H50L56 82H72L78 70H102" {W}/>'),
    "working": (GREEN, '<path d="M24 64C40 36 88 36 104 64C88 92 40 92 24 64Z" fill="#FFFFFF"/>'
                       '<circle cx="64" cy="64" r="17" fill="#2FA65A"/><circle cx="64" cy="64" r="7" fill="#0E2A1A"/>'),
    "done": (GREEN, f'<path d="M34 66L54 86L96 42" {_stroke("#FFFFFF", 13)}/>'),
    "failed": (RED, f'<path d="M42 42L86 86M86 42L42 86" {_stroke("#FFFFFF", 13)}/>'),
}


def _sin(t, phase=0.0):
    return math.sin(2 * math.pi * (t + phase))


def _move(glyph, dx=0.0, dy=0.0, rot=0.0, scale=1.0, cx=64, cy=64):
    return (f'<g transform="translate({dx:.2f} {dy:.2f}) translate({cx} {cy}) rotate({rot:.2f}) scale({scale:.3f}) '
            f'translate({-cx} {-cy})">{glyph}</g>')


def _globe(t):
    """a globe turning: two meridians sweep across, the outline and equator stay"""
    th = math.pi * t
    out = f'<circle cx="64" cy="64" r="32" {W}/><path d="M34 64H94" {_stroke("#FFFFFF", 8)}/>'
    for ph in (0, math.pi / 2):
        rx = abs(32 * math.cos(th + ph))
        if rx > 2:
            out += f'<ellipse cx="64" cy="64" rx="{rx:.2f}" ry="32" {_stroke("#FFFFFF", 7)}/>'
        else:
            out += f'<path d="M64 32V96" {_stroke("#FFFFFF", 7)}/>'
    return out


def _glyph(kind):
    return ICONS[kind][1]


ANIM = {
    "search": lambda t: _move(_glyph("search"), 7 * math.cos(2 * math.pi * t), 7 * _sin(t)),
    "browse": _globe,
    "email": lambda t: _move(_glyph("email"), 4 * _sin(t), -5 * abs(_sin(t))),
    "inbox": lambda t: (f'<rect x="54" y="{12 + 46 * min(1, t * 1.6):.1f}" width="20" height="14" {WF} '
                        f'fill-opacity="{1 if t < .62 else 0}"/>' + _glyph("inbox")),
    "remember": lambda t: (f'<path d="M38 28H90V102L64 84L38 102Z" {W}/>'
                           + _move(f'<path d="M64 44V68M52 56H76" {_stroke("#FFFFFF", 9)}/>', scale=1 + .3 * _sin(t), cy=56)),
    "forget": lambda t: (f'<path d="M38 28H90V102L64 84L38 102Z" {W}/>'
                         + _move(f'<path d="M53 45L75 67M75 45L53 67" {_stroke("#FFFFFF", 9)}/>', rot=90 * t, cy=56)),
    "ui": lambda t: (f'<rect x="28" y="32" width="72" height="64" {W}/><path d="M28 52H100" {W}/>'
                     f'<rect x="40" y="64" width="22" height="20" {WF} fill-opacity="{.55 + .45 * _sin(t):.2f}"/>'
                     f'<rect x="70" y="64" width="18" height="20" {WF} fill-opacity="{.55 - .45 * _sin(t):.2f}"/>'),
    "gif": lambda t: (f'<rect x="28" y="36" width="72" height="56" {W}/>'
                      + _move(f'<path d="M56 50L80 64L56 78Z" {WF}/>', scale=1 + .18 * _sin(t), cx=66)),
    "computer_run": lambda t: (f'<path d="M34 42L56 64L34 86" {G}/>' + (f'<path d="M66 88H96" {G}/>' if t < .5 else "")),
    "computer_write": lambda t: (f'<path d="M30 100H{30 + 66 * t:.1f}" {_stroke("#8FEAAE", 6)}/>'
                                 + _move(_glyph("computer_write"), dx=-14 + 28 * t, dy=-4)),
    "computer_read": lambda t: (f'<path d="M38 26H74L90 42V102H38Z" {_stroke("#8FEAAE", 9)}/>' + "".join(
        f'<path d="M52 {y}H{x}" {_stroke("#8FEAAE", 8)} stroke-opacity="{1 if int(t * 3) == i else .35}"/>'
        for i, (y, x) in enumerate(((58, 76), (72, 76), (86, 66))))),
    "computer_clone": lambda t: (f'<path d="M30 80V30H80" {G}/>'
                                 f'<rect x="{30 + 16 * t:.1f}" y="{30 + 16 * t:.1f}" width="52" height="52" {G}/>'),
    "computer_host": lambda t: (f'<rect x="30" y="30" width="68" height="28" {G}/><rect x="30" y="70" width="68" height="28" {G}/>'
                                f'<rect x="42" y="40" width="9" height="9" {GF} fill-opacity="{1 if t < .5 else .2}"/>'
                                f'<rect x="42" y="80" width="9" height="9" {GF} fill-opacity="{.2 if t < .5 else 1}"/>'),
    "computer_pr": lambda t: (_glyph("computer_pr") + f'<circle cx="40" cy="{82 - 36 * t:.1f}" r="6" {GF}/>'),
    "computer_push": lambda t: (f'<path d="M32 102H96" {G}/>' + f'<g opacity="{min(1, (1 - t) * 3):.2f}">'
                                + _move(f'<path d="M64 92V34" {G}/><path d="M42 56L64 34L86 56" {G}/>', dy=10 - 22 * t) + "</g>"),
    "computer_sites": lambda t: (f'<rect x="28" y="28" width="72" height="72" {G}/><path d="M28 50H100" {G}/><path d="M52 50V100" {G}/>'
                                 + [f'<rect x="33" y="33" width="62" height="12" {GF}/>', f'<rect x="33" y="55" width="14" height="40" {GF}/>',
                                    f'<rect x="57" y="55" width="38" height="40" {GF}/>'][int(t * 3)]),
    "computer_unhost": lambda t: (f'<rect x="30" y="24" width="68" height="28" {G}/><rect x="42" y="34" width="9" height="9" {GF}/>'
                                  + _move(f'<path d="M50 72L78 100M78 72L50 100" {_stroke("#8FEAAE", 11)}/>', scale=.75 + .25 * abs(_sin(t)),
                                          cy=86)),
    "computer_browser": lambda t: (f'<rect x="24" y="30" width="80" height="68" {G}/><path d="M24 50H104" {G}/>'
                                   f'<rect x="33" y="37" width="7" height="7" {GF}/>'
                                   + _move(f'<path d="M56 60L86 72L72 76L66 92Z" {GF}/>', 10 * math.cos(2 * math.pi * t) - 6,
                                           6 * _sin(t))),
    "computer_attach": lambda t: _move(_glyph("computer_attach"), rot=14 * _sin(t)),
    "working": lambda t: ('<path d="M24 64C40 36 88 36 104 64C88 92 40 92 24 64Z" fill="#FFFFFF"/>'
                          f'<circle cx="{64 + 14 * _sin(t):.1f}" cy="64" r="17" fill="#2FA65A"/>'
                          f'<circle cx="{64 + 14 * _sin(t):.1f}" cy="64" r="7" fill="#0E2A1A"/>'),
}
FRAMES, FRAME_MS = 16, 70


def svg(name, glyph=None, gid="t"):
    """one tile. `gid` names its gradient: SVGs drawn on one page share ids, so each needs its own there"""
    (a, b), glyph0 = ICONS[name]
    glyph = glyph0 if glyph is None else glyph
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">'
            f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{a}"/>'
            f'<stop offset="1" stop-color="{b}"/></linearGradient></defs>'
            f'<rect x="6" y="6" width="116" height="116" fill="url(#{gid})"/>{glyph}</svg>\n')


def browser():
    found = os.environ.get("SIBYL_BROWSER")
    for c in [found, r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe", shutil.which("chromium"), shutil.which("chromium-browser"),
              shutil.which("google-chrome")]:
        if c and Path(c).exists():
            return c
    sys.exit("no Chromium browser found: set SIBYL_BROWSER")


def shoot(html, out, w, h):
    with tempfile.TemporaryDirectory() as d:
        page = Path(d) / "p.html"
        page.write_text(html, encoding="utf-8")
        subprocess.run([browser(), "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={d}/prof",
                        "--default-background-color=00000000", f"--window-size={w},{h}", f"--screenshot={out}", page.as_uri()],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


def contact():
    names = list(ICONS)
    cell = 150
    rows = []
    for bg, fg in (("#313338", "#DBDEE1"), ("#FFFFFF", "#313338")):
        cells = "".join(f'<div class="c"><img src="sibyl_{n}.svg" width="64"><div class="s"><img src="sibyl_{n}.svg" width="22">'
                        f'<i>{n.replace("_", ".")}...</i></div><b>{n}</b></div>' for n in names)
        rows.append(f'<div class="r" style="background:{bg};color:{fg}">{cells}</div>')
    w = cell * 8
    html = ("<!doctype html><meta charset=utf-8><style>body{margin:0;font:12px system-ui,sans-serif}.r{display:flex;flex-wrap:wrap;padding:8px}"
            f".c{{width:{cell}px;height:130px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px}}"
            ".s{display:flex;align-items:center;gap:4px;font-size:15px}.s img{vertical-align:middle}b{font-weight:600;opacity:.7}</style>"
            f'<base href="{HERE.as_uri()}/">' + "".join(rows))
    lines = -(-len(names) // 8)
    shoot(html, HERE / "contact.png", w + 16, 2 * (lines * 130 + 16))


def main():
    for n in ICONS:
        (HERE / f"sibyl_{n}.svg").write_text(svg(n), encoding="utf-8")
    if "--svg" in sys.argv:
        return
    for n in ICONS:
        body = (HERE / f"sibyl_{n}.svg").read_text(encoding="utf-8")
        shoot(f"<!doctype html><style>html,body{{margin:0;background:transparent;overflow:hidden}}svg{{display:block}}</style>{body}",
              HERE / f"sibyl_{n}.png", 128, 128)
    contact()
    animated()
    print(f"wrote {len(ICONS)} emojis, {len(ANIM)} animated ones and contact.png in {HERE}")


def animated():
    """sibyl_<kind>_go.gif for every kind in ANIM: all the frames of all of them in one screenshot, cut up with Pillow"""
    try:
        from PIL import Image
    except ImportError:
        sys.exit("the animated emojis need Pillow: pip install pillow")
    kinds = list(ANIM)
    cells = "".join(f'<div style="display:flex">' + "".join(svg(k, ANIM[k](f / FRAMES), f"g{k}") for f in range(FRAMES)) + "</div>"
                    for k in kinds)
    with tempfile.TemporaryDirectory() as d:
        sheet = Path(d) / "sheet.png"
        shoot(f"<!doctype html><style>html,body{{margin:0;background:transparent;overflow:hidden}}svg{{display:block}}</style>{cells}",
              sheet, 128 * FRAMES, 128 * len(kinds))
        big = Image.open(sheet).convert("RGBA")
        for row, k in enumerate(kinds):
            frames = [big.crop((128 * f, 128 * row, 128 * (f + 1), 128 * (row + 1))) for f in range(FRAMES)]
            _gif(frames, HERE / f"sibyl_{k}_go.gif")


def _gif(frames, out):
    """RGBA frames -> a looping GIF with a transparent outside (the tile is square, so a hard edge is right)"""
    from PIL import Image
    pal = None
    done = []
    for im in frames:
        rgb = im.convert("RGB")
        q = rgb.quantize(255, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE) if pal is None \
            else rgb.quantize(palette=pal, dither=Image.Dither.NONE)
        pal = pal or q
        mask = im.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        q.paste(255, mask=mask)
        done.append(q)
    done[0].save(out, save_all=True, append_images=done[1:], duration=FRAME_MS, loop=0, disposal=2, transparency=255,
                 optimize=False)


if __name__ == "__main__":
    main()
