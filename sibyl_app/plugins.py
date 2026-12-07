"""Plugins: Python files in the plugins/ folder that change how one bot thinks and talks. A bot turns them on by name in the
web UI (Bot, Plugins). This is how a bot with a lot of its own personality (like Jarvis, with its lore, slang and habits) runs
on Sibyl without any of that living in Sibyl itself. plugins/ is ignored by git, except the example.

A plugin module can define any of these (all optional):

    NAME = "jarvis"                       # shown in the web UI
    def setup(bot): ...                   # once per bot (bot.row, bot.config = integration, bot.ai = the AI, bot.store, bot.log)
    def system(turn) -> str               # extra system prompt for this reply
    def before(turn) -> None              # change turn.text / turn.extra before the model sees it
    def after(turn, reply) -> None        # change reply.messages / reply.gif after the model answered
    COMMANDS = {"name": handler}          # async def handler(turn, args) -> str | None (prefix + slash on every platform)

A plugin that raises is logged and skipped: it never stops the bot from answering."""
import importlib.util
import logging
from pathlib import Path

log = logging.getLogger("sibyl.plugins")
DIR = Path(__file__).resolve().parent.parent / "plugins"
_loaded = {}


def available():
    if not DIR.is_dir():
        return []
    return sorted(p.stem for p in DIR.glob("*.py") if not p.stem.startswith("_"))


def load(name):
    path = DIR / f"{name}.py"
    if not path.is_file():
        log.warning("plugin %s not found in %s", name, DIR)
        return None
    stamp = path.stat().st_mtime
    hit = _loaded.get(name)
    if hit and hit[0] == stamp:
        return hit[1]
    spec = importlib.util.spec_from_file_location(f"sibyl_plugin_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception:  # noqa: BLE001
        log.exception("plugin %s failed to load", name)
        return None
    _loaded[name] = (stamp, mod)
    return mod


def for_bot(config):
    names = [n.strip() for n in str(config.get("plugins") or "").split(",") if n.strip()]
    return [m for m in (load(n) for n in names) if m]


def call(mods, hook, *args):
    """run a hook in every plugin that has it; -> list of what they returned"""
    out = []
    for m in mods:
        fn = getattr(m, hook, None)
        if fn is None:
            continue
        try:
            out.append(fn(*args))
        except Exception:  # noqa: BLE001
            log.exception("plugin %s: %s failed", getattr(m, "NAME", m.__name__), hook)
    return out


def commands(mods):
    out = {}
    for m in mods:
        out.update(getattr(m, "COMMANDS", {}) or {})
    return out
