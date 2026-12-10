"""What the bots are doing right now, for the Activity page: every answer being worked on (thinking, which model, each tool
step as it runs) and the last few finished ones. Kept in memory only; it's a live view, not a log."""
import collections
import itertools
import time

_ids = itertools.count(1)
LIVE = {}                                 # id -> job
DONE = collections.deque(maxlen=40)       # finished jobs, newest last
MAX_STEPS = 60


def begin(bot_id, bot_name, scope, who="", text="", kind="reply"):
    aid = next(_ids)
    LIVE[aid] = {"id": aid, "bot_id": bot_id, "bot": bot_name, "scope": scope, "who": who, "text": str(text or "")[:200],
                 "kind": kind, "started": time.time(), "ended": 0, "phase": "starting", "chain": "", "model": "",
                 "round": 0, "steps": [], "failed": False, "error": ""}
    return aid


def update(aid, **kw):
    job = LIVE.get(aid)
    if job:
        job.update(kw)


def step(aid, label, kind=None):
    """a tool step started -> its index (for step_done), or None"""
    job = LIVE.get(aid)
    if not job:
        return None
    job["steps"].append({"label": str(label or "")[:300], "kind": kind or "", "started": time.time(), "ended": 0,
                         "state": "running"})
    del job["steps"][:-MAX_STEPS]
    job["phase"] = "working"
    return len(job["steps"]) - 1


def step_done(aid, idx, label=None, failed=False):
    job = LIVE.get(aid)
    if not job or idx is None or not 0 <= idx < len(job["steps"]):
        return
    s = job["steps"][idx]
    s.update(ended=time.time(), state="failed" if failed else "done")
    if label:
        s["label"] = str(label)[:300]
    if not any(x["state"] == "running" for x in job["steps"]):
        job["phase"] = "thinking"


def end(aid, failed=False, error=""):
    job = LIVE.pop(aid, None)
    if not job:
        return
    for s in job["steps"]:
        if s["state"] == "running":
            s.update(state="stopped", ended=time.time())
    job.update(ended=time.time(), phase="failed" if failed else "done", failed=failed, error=str(error or "")[:300])
    DONE.append(job)


def snapshot():
    now = time.time()
    return {"now": now, "live": sorted(LIVE.values(), key=lambda j: j["started"]), "recent": list(reversed(DONE))}
