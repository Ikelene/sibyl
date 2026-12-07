"""An example plugin. Copy it to plugins/<name>.py, then turn it on for a bot in the web UI (Bot, Personality, Plugins).

Plugins are how a bot with its own big personality runs on Sibyl without Sibyl knowing about it: its lore, slang, running
jokes, rules about who gets which memories, its own commands. Everything in plugins/ except this file is ignored by git, so
private personalities never end up in the public repo. See sibyl_app/plugins.py for every hook."""
import random

NAME = "example"


def setup(bot):
    bot.log.info("example plugin loaded for %s", bot.row["name"])


def system(turn):
    """extra instructions for this one reply"""
    if turn.is_owner:
        return "\n[EXAMPLE]: the person talking is your owner. be extra nice to them.\n"
    return ""


def before(turn):
    """change what the model sees (turn.text), or stash things in turn.extra for after()"""
    turn.extra["shouted"] = turn.text.isupper() and len(turn.text) > 3


def after(turn, reply):
    """change what gets sent: reply.messages (list of str), reply.gif (a link or '')"""
    if turn.extra.get("shouted") and reply.messages:
        reply.messages.insert(0, "no need to shout")


async def coin(turn, args):
    return random.choice(["heads", "tails"])


COMMANDS = {"coin": coin}  # s!coin, and /coin on Discord and Ember
