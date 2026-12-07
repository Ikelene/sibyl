# Running Jarvis on Sibyl

Sibyl was built so the Jarvis bots (Discord, Ember, Fluxer) can move onto it. This is the plan for that move. None of
Jarvis's own personality goes into this repo: it is entered on the running Sibyl's **AI** page (name Jarvis, his persona,
chat style and features), so it lives in that Sibyl's `data/sibyl.db`, not in git.

## What Sibyl already covers

| Jarvis today | On Sibyl |
|---|---|
| three separate processes (discordbot@jarvis, fluxerbot-jarvis, bonfire-jarvis) | three bots in one Sibyl, all the same AI |
| Jarvis Core gateway on .106:8600 picks the model | a chain: Ollama on .106 first, cloud keys as fallback |
| claude mode per channel | a `claude` chain, switched with `j!model claude` |
| jarvis_style (1 to 6 words, two messages, lowercase) | Chat style: max 2 messages, 9 words, lowercase |
| random typing time between messages | Chat style typing pauses |
| jarvis_gifs (Saved Media, Klipy) | GIFs feature (Ember token = his own on Ember, the shared one for Discord/Fluxer) |
| jarvis_ui ([ui: ...] with qwen3:8b) | Dynamic UI feature, UI chain = qwen3:8b (same validator, ported) |
| memories only in Nat's servers and DMs | "Memories everywhere" off (the default) |
| prefix `j!` | Prefix `j!` |
| tools off by default | Web / Email features off |

## Where Jarvis lives

The persona text (Jarvis Core's system prompt with the STYLE, twist, disagreeing, Christmas, slang and secret third
options parts folded into it) goes in the AI page's Persona box. Chat style and features go on the same page. The three
bots only hold the Jarvis tokens, owners and the `j!` prefix.

A private plugin (`plugins/jarvis.py`) is still possible for things a prompt can't do, like `j!sentence` or dropping
blocked GIFs, but it isn't needed to run him.

## Not on Sibyl yet

- **Voice** (Ember `/join /leave /listen /say`, Discord voice_cog, Polly voice): Sibyl has no voice support. Until it
  does, keep the Ember Jarvis voice running where it is, or add a voice plugin hook first.
- **Jarvis Core's own memories:** Sibyl keeps its own. Export them from Jarvis Core and add them on the Memories page
  (or straight into `memories` in `data/sibyl.db`) before switching over.
- **Images he generates** (imagen in bot.py): not a Sibyl tool yet.

## Switching over

1. Install Sibyl on LXC 220 next to the old bots, data folder in `/opt/sibyl/data`.
2. Add the Ollama provider (.106) and the claude provider, and the chains `local`, `claude`, and `ui` (qwen3:8b).
3. Fill in the AI page as Jarvis and check him in the Playground.
4. Add the three bots with the Jarvis tokens, **disabled**. Stop the old Fluxer Jarvis first, enable it on Sibyl, check,
   then Discord, then Ember (Ember last: voice stays on the old one until Sibyl has it).
