"""Fluxer. One gateway connection; commands work with the prefix (Fluxer bots have no slash commands)."""
import asyncio

from .gateway import Connection, GatewayBot


# Discord's gateway intents, in case Fluxer holds to them: servers, server and direct messages, reactions, message content
FLUXER_INTENTS = 1 | (1 << 9) | (1 << 10) | (1 << 12) | (1 << 15)


class FluxerBot(GatewayBot):
    platform = "fluxer"

    async def start(self):
        url = (self.config.get("fluxer") or {}).get("discovery_url") or "https://fluxer.app/.well-known/fluxer"
        conn = Connection(self, url, "fluxer.app")
        conn.intents = FLUXER_INTENTS
        self.conns["primary"] = conn
        await conn.run()
        await asyncio.sleep(0)
