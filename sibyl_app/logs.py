"""Python logging into the store, so the web UI's Logs page shows everything. A record can carry the bot it is about:
log.info("...", extra={"bot": bot_id})."""
import logging
import sys


class StoreHandler(logging.Handler):
    def __init__(self, store):
        super().__init__(logging.INFO)
        self.store = store

    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + logging.Formatter().formatException(record.exc_info)
            self.store.log(record.levelname.lower(), record.name, msg, getattr(record, "bot", None))
        except Exception:  # noqa: BLE001 - logging must never take the bot down
            pass


def setup(store):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))
    root.handlers = [console, StoreHandler(store)]
    for noisy in ("discord.gateway", "discord.client", "discord.http", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
