# Running Jarvis on Sibyl

Sibyl was built so the Jarvis bots (Discord, Ember, Fluxer) can move onto it. This is the plan for that move. None of
Jarvis's own personality goes into this repo: it lives in a private plugin, `plugins/jarvis.py` (git ignores everything
in `plugins/` except the example).

## What Sibyl already covers

| Jarvis today | On Sibyl |
|---|---|
| three separate processes (discordbot@jarvis, fluxerbot-jarvis, bonfire-jarvis) | three bots in one Sibyl, same plugin |
| Jarvis Core gateway on .106:8600 picks the model | a chain: Ollama on .106 first, cloud keys as fallback |
| claude mode per channel | a `claude` chain, switched with `j!model claude` |
| jarvis_style (1 to 6 words, two messages, lowercase) | Chat style: max 2 messages, 9 words, lowercase |
| random typing time between messages | Chat style typing pauses |
| jarvis_gifs (Saved Media, Klipy) | GIFs feature (Ember token = his own on Ember, the shared one for Discord/Fluxer) |
| jarvis_ui ([ui: ...] with qwen3:8b) | Dynamic UI feature, UI chain = qwen3:8b (same validator, ported) |
| memories only in Nat's servers and DMs | "Memories everywhere" off (the default) |
| prefix `j!` | Prefix `j!` |
| tools off by default | Web / Email features off |

## What goes in the plugin

The parts that are only Jarvis, moved as they are from `jarvis-bots/bonfirebots`:

- `system(turn)`: the STYLE_LOCK text, the [ADD A TWIST] examples, slang (`jarvis_slang`), the secret third options
  (`jarvis_third`), names (`jarvis_names`), and the [THIS REPLY] shape (Santa in December, skinning people who disagree).
- `before(turn)`: `jarvis_style.disagrees()` on the message he's answering, the memory rules / translation note.
- `after(turn, reply)`: `jarvis_style.jolly()` on `reply.messages` (ho ho ho, "i will skin you alive"), the blocked GIF
  list (`jarvis_gifs.blocked`: drop `reply.gif` when it matches).
- `COMMANDS`: `sentence` (`j!sentence`) and any other Jarvis-only commands from `jarvis_commands`.

The persona text (Jarvis Core's system prompt, without its example replies and old GIF list, see `jarvis_style.persona`)
goes in each bot's Persona box.

## Not on Sibyl yet

- **Voice** (Ember `/join /leave /listen /say`, Discord voice_cog, Polly voice): Sibyl has no voice support. Until it
  does, keep the Ember Jarvis voice running where it is, or add a voice plugin hook first.
- **Jarvis Core's own memories:** Sibyl keeps its own. Export them from Jarvis Core and add them on the Memories page
  (or straight into `memories` in `data/sibyl.db`) before switching over.
- **Images he generates** (imagen in bot.py): not a Sibyl tool yet.

## Switching over

1. Install Sibyl on LXC 220 next to the old bots, data folder in `/opt/sibyl/data`.
2. Add the Ollama provider (.106) and the claude provider, and the chains `local`, `claude`, and `ui` (qwen3:8b).
3. Write `plugins/jarvis.py` from the modules above, run it against a scratch copy of the smoke tests.
4. Add the three bots with the Jarvis tokens, **disabled**. Stop the old Fluxer Jarvis first, enable it on Sibyl, check,
   then Discord, then Ember (Ember last: voice stays on the old one until Sibyl has it).
