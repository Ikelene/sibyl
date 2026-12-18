"""Discord, through discord.py. Needs the Message Content intent turned on in the Developer Portal."""
import asyncio
import base64
import io

import discord
from discord import app_commands

from .. import emojis, files
from ..brain import strip_mention
from .base import COMMANDS, BotBase, Ctx, slash_arg, turn_for

MAX_IMAGE = 8_000_000


class DiscordBot(BotBase):
    platform = "discord"

    def __init__(self, row, store, router):
        super().__init__(row, store, router)
        intents = discord.Intents.default()
        intents.message_content = True
        self.client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self.client)
        self._emojis_synced = False
        self._setup_events()
        self._setup_slash()

    # ---- events ----
    def _setup_events(self):
        c = self.client

        @c.event
        async def on_ready():
            self.user_id, self.user_name = str(c.user.id), c.user.name
            self.autonomy.ensure_idle()  # scheduled tasks and free will run from its half-minute loop
            self.status, self.error = "online", ""
            self.log.info("Discord ready as %s (%s) in %d servers", c.user, c.user.id, len(c.guilds))
            try:
                await self.tree.sync()
            except Exception as e:  # noqa: BLE001
                self.log.warning("syncing slash commands failed: %s", e)
            if not self._emojis_synced:  # on_ready comes again after every reconnect: once per start is enough
                self._emojis_synced = True
                asyncio.create_task(self.sync_emojis())

        @c.event
        async def on_message(message):
            me = self.client.user
            if not me or message.author.id == me.id or message.webhook_id:
                return
            if message.author.bot and (not self.hears_bots() or message.author.name.lower() == me.name.lower()):
                return
            await self.on_message(message)

    def _turn(self, message, text):
        guild = message.guild
        is_dm = guild is None
        scope = f"discord:{guild.id if guild else 'dm'}:{message.channel.id}"
        owner = str(self.row.get("owner_id") or "")
        owner_space = (is_dm and str(message.author.id) == owner) or (guild is not None and str(guild.owner_id) == owner)
        return turn_for(self, scope, text, message.author.id, message.author.display_name, guild_id=str(guild.id) if guild else "",
                        channel_id=str(message.channel.id), is_dm=is_dm, owner_space=owner_space, extra={"message": message})

    def _can_manage(self, user, guild):
        if str(user.id) == str(self.row.get("owner_id") or ""):
            return True
        perms = getattr(user, "guild_permissions", None)
        return bool(guild and perms and (perms.manage_guild or perms.administrator))

    async def on_message(self, message):
        if message.guild and not self.allowed_channel(message.channel.id):
            return
        text = message.content or ""
        parsed = None if message.author.bot else self.parse_prefix(text)
        if parsed:
            name, args = parsed
            turn = self._turn(message, args)

            async def answer(out, ephemeral=False):
                await message.reply(out[:2000], mention_author=False)
            if await self.command(Ctx(turn, self._can_manage(message.author, message.guild), answer), name, args):
                return
        me = self.client.user
        mentioned = me in message.mentions
        replied = bool(message.reference and isinstance(message.reference.resolved, discord.Message)
                       and message.reference.resolved.author.id == me.id)
        turn = self._turn(message, strip_mention(text, me.id) or "(no words)")
        if message.author.bot:
            self.mark_bot(turn)
        decision = await self.gate(turn, mentioned, replied, self.named(text))
        if not decision:
            return
        await files.read(turn, self.attachments_of(message), images=self.ai["features"].get("images"))
        await self.answer_turn(turn, decision=decision)

    @staticmethod
    def attachments_of(message):
        """its files, and the files of the message it replies to"""
        def wrap(a, replied=False):
            async def fetch(limit, a=a):
                return (await a.read())[:limit]
            return files.Attachment(a.filename, a.content_type or "", int(a.size or 0), fetch, replied)
        out = [wrap(a) for a in message.attachments]
        ref = message.reference.resolved if message.reference else None
        if isinstance(ref, discord.Message):
            out += [wrap(a, True) for a in ref.attachments]
        return out

    # ---- slash commands: the same commands; only the ones that read something get a text field ----
    def _setup_slash(self):
        for name, desc in list(COMMANDS.items()) + [(n, f"{n} ({self.row['name']})") for n in self.command_names() if n not in COMMANDS]:
            self.tree.add_command(self._slash(name, desc[:100]))

    def _slash(self, name, desc):
        arg = slash_arg(name)

        async def run(interaction: discord.Interaction, text: str = ""):
            guild = interaction.guild
            scope = f"discord:{guild.id if guild else 'dm'}:{interaction.channel_id}"
            owner = str(self.row.get("owner_id") or "")
            turn = turn_for(self, scope, text, interaction.user.id, interaction.user.display_name, guild_id=str(guild.id) if guild else "",
                            channel_id=str(interaction.channel_id), is_dm=guild is None,
                            owner_space=(guild is None and str(interaction.user.id) == owner) or (guild is not None and str(guild.owner_id) == owner))
            state = {"used": False}
            if name == "ask":
                await interaction.response.defer(thinking=True)
                state["used"] = True

            async def answer(out, ephemeral=False):
                if not state["used"]:
                    state["used"] = True
                    await interaction.response.send_message(out[:2000], ephemeral=ephemeral)
                else:
                    await interaction.followup.send(out[:2000], ephemeral=ephemeral)
            await self.command(Ctx(turn, self._can_manage(interaction.user, guild), answer), name, text)
        if not arg:
            async def bare(interaction: discord.Interaction):
                await run(interaction)
            return app_commands.Command(name=name, description=desc, callback=bare)
        if arg[1]:
            async def needs(interaction: discord.Interaction, text: str):
                await run(interaction, text)
            cb = needs
        else:
            cb = run
        return app_commands.Command(name=name, description=desc, callback=app_commands.describe(text=arg[0][:100])(cb))

    # ---- status-line emojis: application emojis, usable in every server and DM without any permission ----
    def emoji_place(self, turn):
        return "app"

    async def sync_emojis(self):
        app = self.client.application_id

        async def request(method, path, body):
            kw = {} if body is None else {"json": body}
            return await self.client.http.request(discord.http.Route(method, path), **kw)
        try:
            ids = await emojis.sync(request, f"/applications/{app}/emojis")
        except Exception as e:  # noqa: BLE001 - no icons then, and the status lines still go out
            self.log.warning("couldn't list the application emojis: %s", e)
            return
        if ids != self.emoji_ids("app"):
            self.save_emojis("app", ids)
        self.log.info("status-line emojis ready: %d of %d", len(ids), len(emojis.names()))

    # ---- I/O ----
    def typing(self, turn):
        message = turn.extra.get("message")
        channel = message.channel if message else self.client.get_channel(int(turn.channel_id))
        return channel.typing()

    async def send_text(self, turn, text):
        message = turn.extra.get("message")
        channel = message.channel if message else (self.client.get_channel(int(turn.channel_id)) or
                                                   await self.client.fetch_channel(int(turn.channel_id)))
        return await channel.send(text[:2000])

    async def send_file(self, turn, name, data, mime):
        message = turn.extra.get("message")
        channel = message.channel if message else (self.client.get_channel(int(turn.channel_id)) or
                                                   await self.client.fetch_channel(int(turn.channel_id)))
        await channel.send(file=discord.File(io.BytesIO(data), filename=name))

    @staticmethod
    def _emoji(message, emoji):
        """':name:' -> the server's emoji of that name; anything else goes through as it is"""
        if emoji.startswith(":") and message.guild:
            found = discord.utils.get(message.guild.emojis, name=emoji.strip(":"))
            return found or None
        return emoji

    async def add_reaction(self, turn, emoji):
        message = turn.extra.get("message")
        target = DiscordBot._emoji(message, emoji) if message else None
        if not target:
            return False
        await message.add_reaction(target)
        return True

    def custom_emojis(self, turn):
        message = turn.extra.get("message")
        return [f":{e.name}:" for e in (message.guild.emojis if message and message.guild else [])][:30]

    async def edit_text(self, turn, handle, text):
        if handle is None:
            return await self.send_text(turn, text)
        await handle.edit(content=text[:2000])

    async def dm_owner(self, text):
        user = await self.client.fetch_user(int(self.row["owner_id"]))
        await user.send(text[:2000])

    async def start(self):
        try:
            await self.client.start(self.row["token"])
        except discord.LoginFailure:
            self.status, self.error = "error", "Discord refused the token"
            raise
        except discord.PrivilegedIntentsRequired:
            self.status, self.error = "error", "turn on the Message Content intent in the Discord Developer Portal"
            raise

    async def stop(self):
        await super().stop()
        await self.client.close()
        await asyncio.sleep(0)
