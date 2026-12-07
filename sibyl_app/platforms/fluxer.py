"""Fluxer. One gateway connection; commands work with the prefix (Fluxer bots have no slash commands)."""
import asyncio

from .gateway import Connection, GatewayBot


class FluxerBot(GatewayBot):
    platform = "fluxer"

    async def start(self):
        url = (self.config.get("fluxer") or {}).get("discovery_url") or "https://fluxer.app/.well-known/fluxer"
        conn = Connection(self, url, "fluxer.app")
        self.conns["primary"] = conn
        await conn.run()
        await asyncio.sleep(0)
