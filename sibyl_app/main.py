"""Start Sibyl: the store, the web UI, every enabled bot, and the update checker."""
import argparse
import asyncio
import logging
import os
from pathlib import Path

from . import NAME, logs
from .manager import Manager
from .providers import Router
from .store import Store
from .version import UpdateChecker, info

log = logging.getLogger("sibyl")


async def amain(args):
    data = Path(args.data).resolve()
    data.mkdir(parents=True, exist_ok=True)
    store = Store(str(data / "sibyl.db"))
    logs.setup(store)
    v = info()
    log.info("%s %s starting (data in %s)", NAME, v["short"] or "(no git)", data)
    router = Router(store)
    manager = Manager(store, router)
    updates = UpdateChecker(store, manager)

    from .web.server import serve
    runner = await serve(store, manager, router, updates, args.host, args.port)
    if not store.get("web.password_hash"):
        log.warning("first run: open http://%s:%s from this machine or your local network to set the admin password",
                    "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host, args.port)
    manager.start_all()
    tasks = [asyncio.create_task(updates.run())]

    async def housekeeping():
        while True:
            store.prune()
            await asyncio.sleep(3600)
    tasks.append(asyncio.create_task(housekeeping()))
    try:
        await asyncio.Event().wait()
    finally:
        for bid in list(manager.tasks):
            await manager.stop(bid)
        await runner.cleanup()


def main():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    ap = argparse.ArgumentParser(prog="sibyl", description="Sibyl: one AI on Discord, Ember and Fluxer, set up in a web UI")
    ap.add_argument("--host", default=os.getenv("SIBYL_HOST", "0.0.0.0"),
                    help="web UI address (default 0.0.0.0: reachable on your LAN; it refuses anything from outside it)")
    ap.add_argument("--port", type=int, default=int(os.getenv("SIBYL_PORT", "8710")), help="web UI port (default 8710)")
    ap.add_argument("--data", default=os.getenv("SIBYL_DATA", "data"), help="folder for the database (default ./data)")
    args = ap.parse_args()
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
