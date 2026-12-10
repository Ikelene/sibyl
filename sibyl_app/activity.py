"""What the bots are doing right now, for the Activity page: every answer being worked on (thinking, which model, each tool
step as it runs) and the last few finished ones. Kept in memory only; it's a live view, not a log."""
import collections
import itertools
import time

_ids = itertools.count(1)
LIVE = {}                                 # id -> job
DONE = collections.deque(maxlen=40)       # finished jobs, newest last
MAX_STEPS = 60
TASKS = {}                                # id -> the asyncio task doing the work (for Stop)
LONG_AFTER = 40                           # seconds before an answer counts as a long job others needn't wait for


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


def attach(aid, task):
    if aid in LIVE:
        TASKS[aid] = task


def stop(aid):
    """stop a running answer (the Activity page's Stop) -> False if it's not running any more"""
    job, task = LIVE.get(aid), TASKS.get(aid)
    if not job or not task or task.done():
        return False
    job["stopping"] = True
    job["phase"] = "stopping"
    task.cancel()
    return True


def stopping(aid):
    return bool((LIVE.get(aid) or {}).get("stopping"))


def long_job(scope, now=None, exclude=None):
    """a long answer running in this chat (computer work under way, or just slow) -> the job, or None"""
    now = now or time.time()
    for j in sorted(LIVE.values(), key=lambda j: j["started"]):
        if j["scope"] == scope and j["id"] != exclude and ((j.get("computer") and j["steps"]) or now - j["started"] >= LONG_AFTER):
            return j
    return None


def describe(job, now=None):
    now = now or time.time()
    last = next((s["label"] for s in reversed(job["steps"])), "")
    return (f"for {job['who'] or 'someone'}" + (f" ({job['text'][:120]!r})" if job["text"] else "") +
            f", started {int((now - job['started']) // 60)} min {int((now - job['started']) % 60)} s ago" +
            (f", now on: {last}" if last else ""))


def end(aid, failed=False, error=""):
    TASKS.pop(aid, None)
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
