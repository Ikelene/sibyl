<p align="center">
  <img src="assets/sibyl.svg" alt="Sibyl" width="900">
</p>

<p align="center">
  <strong>One self-hosted AI on Discord, Ember and Fluxer at once, set up in its own web UI.</strong>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="Discord" src="https://img.shields.io/badge/Discord-5865F2?style=flat-square&logo=discord&logoColor=white">
  <img alt="Ember" src="https://img.shields.io/badge/Ember-FF6A2B?style=flat-square">
  <img alt="Fluxer" src="https://img.shields.io/badge/Fluxer-8B5CFF?style=flat-square">
  <img alt="Ollama" src="https://img.shields.io/badge/local%20AI-Ollama-0B0A12?style=flat-square">
  <img alt="MIT License" src="https://img.shields.io/badge/license-MIT-FFC53D?style=flat-square">
</p>

# Sibyl

Sibyl is one AI that lives on Discord, Ember and Fluxer at the same time, from one process. The AI (its name, persona,
models, chat style, features and memories) is set once on the **AI** page and shared by every bot. A bot is only the
integration: the account on one chat service, its owner, and when it answers there. Everything is configured in a web
UI: no config files to edit.

## Features

- **Three platforms at once:** Discord, Ember (every instance it's installed on, plus Nookara DMs) and Fluxer.
- **Local or cloud AI:** Ollama on your own hardware, OpenAI, Gemini, Anthropic, OpenRouter, or any OpenAI-compatible server.
- **Model chains with fallback:** a chain is a list of models tried in order. Every key of a step is tried before the
  next step, so a key that runs out of credit or gets rate limited hands over to the next one. Failing keys sit out for a while.
- **Pick the model with a command:** `s!model fast` (or `/model`) switches a channel to another chain.
- **Chats like a person:** several short messages with typing in between, an optional word cap and lowercase mode.
- **Memories:** people tell it things and it remembers. By default memories are only used in the owner's DMs and servers,
  so strangers can't fish for them. Manage, edit and delete them in the web UI.
- **GIFs:** like the Ember GIF picker: the owner's saved GIFs first, then Ember's GIF search or Klipy.
- **Ember dynamic UI:** polls, forms, buttons and cards under its messages, drawn by a second (bigger) model, with real vote counts.
- **Web search and browsing:** SearXNG or DuckDuckGo, and it reads links. Private network addresses are refused.
- **Email:** sends mail through your SMTP server. Owner only by default, with an allowed-recipients list.
- **Pictures:** looks at images people send, when the model can.
- **Plugins:** Python files that add a personality's own habits and commands (how Jarvis runs on Sibyl, see [PORTING-JARVIS.md](PORTING-JARVIS.md)).
- **Credits:** every bot has a `credits` command: who made Sibyl, the repo, and the git commit and pull date it runs.
- **Update alerts:** Sibyl checks GitHub, and every bot DMs its owner once when a newer version is out.
- **Web UI:** overview, the AI (persona, a playground to talk to it), features (each with its own model), bots, providers, model chains, memories,
  live logs, conversation history, and settings.

## Quick start

```bash
git clone https://github.com/Ikelene/sibyl.git
cd sibyl
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python sibyl.py
```

Then open `http://<this machine's LAN address>:8710` (or `http://127.0.0.1:8710` on the machine itself):

1. **Set the admin password** (first run).
2. **Providers:** add one. For local AI, pick *Ollama* and enter where it runs, like `http://192.168.1.50:11434`.
   Press *Models* to check it answers.
3. **Models:** make a chain, like `local` with `qwen3:8b`, and add fallbacks (say, a Gemini key) under it.
4. **AI:** name it, write its persona and pick its chain. Try it in the **Playground** tab.
   **Features:** turn on what it can do. Each feature can use its own chain: a stronger model for emails, one that can
   see for pictures, a bigger one for web answers and dynamic UI.
5. **Bots:** add one per chat service: platform, token, and **your user ID on that platform** (the owner: it can always
   manage the bot and gets the update DMs), plus when it answers. Then talk to it in chat.

Options: `--host`, `--port`, `--data` (or `SIBYL_HOST`, `SIBYL_PORT`, `SIBYL_DATA` in `.env`). Everything Sibyl keeps
(tokens, API keys, memories, logs) is in `data/sibyl.db`: keep that folder private and back it up.

## The web UI only answers your local network

Sibyl's web UI checks every request. It answers when the request comes straight from this machine or your LAN, to a
local address. Anything that came through a **Cloudflare tunnel, a reverse proxy or a forwarded port** gets refused,
page and all.

To use it from outside, set a remote username and password under **Settings, Remote access**. That can only be done
from the local network, and it's separate from the admin password. Remote sign-ins last 2 days, lock out after 5 wrong
tries, and can never change the admin password or remote access itself. Turning remote access off ends every remote
session at once. Put it behind HTTPS (a Cloudflare tunnel does that for you).

## Platform setup

**Discord:** create an application in the [Developer Portal](https://discord.com/developers/applications), add a bot,
turn on the **Message Content Intent**, and invite it with the `bot` and `applications.commands` scopes.
Your owner ID is your Discord user ID (Developer Mode, right-click yourself, Copy User ID).

**Ember:** make a bot in Nookara, copy its token, and install it on your servers. One token covers every instance it's
installed on. Set your **owner username** too: Ember instances give you a different ID on each one.

**Fluxer:** make a bot on Fluxer and copy its token. Fluxer bots use the prefix (`s!help`), there are no slash commands.

**Status-line emojis** (for "show its work"): each tool's status line starts with its own icon from `assets/emoji`.
Discord uploads them as application emojis by itself, nothing to set up. Ember bots can't upload emojis: add the PNGs
from `assets/emoji` to one of your servers (keep the file names as emoji names) and post them all in one message; the bot
learns their ids from it. Other servers need the bot to have **Use external emojis**, or the lines go out without icons.
On Fluxer the bot adds them itself in servers you own when it has **Manage Emojis**; in other servers it uses any
`sibyl_*` emojis a manager added. `emojis` shows which ones it has where it's asked.

## Commands

Prefix commands work everywhere (default prefix `s!`, set per bot); Discord and Ember also get slash commands.

| Command | What it does |
|---|---|
| `help` | what the bot can do |
| `credits` | made by Ikelene, the repo, the commit and pull date |
| `ask <text>` | ask it something |
| `model [name]` | see the channel's model chain, or switch it (server managers and the owner) |
| `reset` | forget this channel's conversation |
| `remember <fact>` / `forget <text>` / `memories` | your memories |
| `ping` | is it alive |
| `emojis` | which status-line emojis it has here (Ember and Fluxer, prefix only) |

## Updating

```bash
git pull
pip install -r requirements.txt
```

Then restart Sibyl. The Overview page shows the commit you run and whether a newer one is out.

## Tests

```bash
pip install pytest
python -m pytest tests
```

The tests run offline: nothing talks to a platform or a model.

## Credits

Sibyl is made by [Ikelene](https://github.com/Ikelene). MIT licensed. Icons in the web UI are from [Lucide](https://lucide.dev) (ISC).
