"""Start Sibyl: the store, the web UI, every enabled bot, and the update checker."""
import argparse
import asyncio
import logging
import os
from pathlib import Path

from . import NAME, logs
from .brain import sandbox_for
from .manager import Manager
from .providers import Router
from .store import Store
from .version import UpdateChecker, info

log = logging.getLogger("sibyl")


async def start_computer(store, data, args):
    """computer mode's two small parts: the static host for what the AI makes (its own port, nothing from the admin UI), and a
    clean slate for sandboxes (containers left from a crash go; each idle one is removed later)"""
    from .sites import serve_sites
    box = sandbox_for(store)
    runner = await serve_sites(box.sites.root, lambda: store.settings().get("computer.host_domain") or "", args.host, args.sites_port)
    if any(store.ai(k)["features"].get("computer") for k in [""] + store.ai_keys()):
        try:
            await box.cleanup_leftovers()
        except Exception as e:  # noqa: BLE001 - no docker here is fine until someone uses computer mode
            log.info("no sandbox cleanup (%s)", e)
    return runner


async def computer_housekeeping(store):
    while True:
        await asyncio.sleep(60)
        try:
            box = sandbox_for(store)
            await box.reap()
            box.sites.prune(int(box.cfg.get("computer.site_days") or 14))
        except Exception as e:  # noqa: BLE001
            log.warning("computer housekeeping: %s", e)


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
    sites_runner = await start_computer(store, data, args)
    tasks = [asyncio.create_task(updates.run())]

    async def housekeeping():
        while True:
            store.prune()
            await asyncio.sleep(3600)
    tasks.append(asyncio.create_task(housekeeping()))
    tasks.append(asyncio.create_task(computer_housekeeping(store)))
    try:
        await asyncio.Event().wait()
    finally:
        for bid in list(manager.tasks):
            await manager.stop(bid)
        await sandbox_for(store).shutdown()
        await sites_runner.cleanup()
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
    ap.add_argument("--sites-port", type=int, default=int(os.getenv("SIBYL_SITES_PORT", "8711")),
                    help="port for the sites the AI hosts: plain static files, separate from the web UI (default 8711)")
    ap.add_argument("--data", default=os.getenv("SIBYL_DATA", "data"), help="folder for the database (default ./data)")
    ap.add_argument("--instance", default=os.getenv("SIBYL_INSTANCE", ""),
                    help="a short name for this Sibyl when several run on one machine, so their computer-mode sandboxes stay apart")
    args = ap.parse_args()
    os.environ["SIBYL_INSTANCE"] = args.instance
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
