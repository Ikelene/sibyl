# Autonomy ("Act on his own") and reactions

Features, Act on his own. Off: nothing changes (a ping, reply or his name still gets an answer, nothing else).

On, for every message in a channel the bot can read:
1. Cheap score, no model: a ping or reply to him always goes on; his name very likely; a message soon after he spoke (the follow-up
   window) sometimes; anything else a small random sample. "How chatty" (0-100) scales all of it except direct pings.
2. A candidate goes to the decision model (`autonomy_chain`, pick a cheap one) with the last messages of the channel and returns
   `{"action": "reply"|"react"|"both"|"ignore", "emoji": "..."}`. Anything unreadable means ignore.
3. Rules around it: his owner's pings and name are always answered (switch), DMs always answered, the allow / deny channel lists,
   quiet hours (Edmonton time) and a pause between his own words apply to everything that isn't a direct ping, and the loop guard stays.
   Other bots' messages are never read.
4. Spontaneous talk: after a random quiet time (min to max minutes) in a channel where people spoke in the last 6 hours, a chance
   he says something, or SKIPs. At most N per channel per day, never in quiet hours, never twice in a row, and in a DM only within
   2 hours of the person writing to him.

His memory of the channel is a rolling window of the last 14 messages kept in memory only; it is not saved and gone on restart (so are
the daily counts).

Reactions: `[react: 😂]` anywhere in a reply (alone = reaction only). Custom emojis as `:name:` (Discord looks it up in the server).
Ember and Fluxer: `PUT /channels/:c/messages/:m/reactions/:emoji/@me`; the bot needs the Add Reactions permission.

Switches to check
- Discord: Message Content Intent on in the Developer Portal (already needed for replies); the bot needs Add Reactions.
- Ember has no intents: it delivers every message and reactions need the Add Reactions permission for the bot's role.
- Fluxer: Sibyl now sends Discord's intents (servers, messages, DMs, reactions, message content). Not verified against Fluxer.
