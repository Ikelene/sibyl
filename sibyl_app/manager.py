"""Runs every enabled bot at once, each in its own supervised task, and restarts one when the web UI changes it."""
import asyncio
import logging

log = logging.getLogger("sibyl.manager")
PLATFORMS = ("discord", "ember", "fluxer", "nookara")


def make(row, store, router):
    p = row["platform"]
    if p == "discord":
        from .platforms.discord_bot import DiscordBot
        return DiscordBot(row, store, router)
    if p == "ember":
        from .platforms.ember import EmberBot
        return EmberBot(row, store, router)
    if p == "fluxer":
        from .platforms.fluxer import FluxerBot
        return FluxerBot(row, store, router)
    if p == "nookara":
        from .platforms.nookara import NookaraBot
        return NookaraBot(row, store, router)
    raise ValueError(f"unknown platform {p}")


class Manager:
    def __init__(self, store, router):
        self.store = store
        self.router = router
        self.bots = {}    # id -> bot object
        self.tasks = {}   # id -> task

    def running(self):
        return [b for b in self.bots.values() if b.status == "online"]

    def status(self, bid):
        b = self.bots.get(bid)
        if not b:
            return {"status": "stopped", "error": "", "user": ""}
        return {"status": b.status, "error": b.error, "user": b.user_name, "user_id": b.user_id}

    async def _supervise(self, bid):
        delay = 10
        while True:
            row = self.store.bot(bid)
            if not row or not row["enabled"]:
                return
            bot = None
            try:
                bot = make(row, self.store, self.router)
                self.bots[bid] = bot
                await bot.start()
                bot.status = "stopped"
            except asyncio.CancelledError:
                if bot:
                    await bot.stop()
                raise
            except Exception as e:  # noqa: BLE001
                log.exception("bot %s crashed", row["name"], extra={"bot": bid})
                if bot:
                    bot.status, bot.error = "error", bot.error or str(e)[:300]
                    await bot.stop()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    def start(self, bid):
        if bid in self.tasks and not self.tasks[bid].done():
            return
        self.tasks[bid] = asyncio.create_task(self._supervise(bid))

    async def stop(self, bid):
        t = self.tasks.pop(bid, None)
        if t:
            t.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(t), 10)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        b = self.bots.pop(bid, None)
        if b:
            b.status = "stopped"

    async def restart(self, bid):
        await self.stop(bid)
        row = self.store.bot(bid)
        if row and row["enabled"]:
            self.start(bid)

    def start_all(self):
        for row in self.store.bots():
            if row["enabled"]:
                self.start(row["id"])
