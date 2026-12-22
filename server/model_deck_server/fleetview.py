"""What each standalone machine's llama-swap serves, read beside the requests instead of in front of them.

Admission, the catalog and the LAN model lists take each standalone machine's last answer. Listing an answer older
than REFRESH seconds starts a new read in the background, so a request never waits on another machine. One read
asks for every list at once (what runs and what is offered). The first list to find a machine that has not
answered since the server started waits for its first read, at most FIRST seconds and only once, so a restart does
not leave its models out of the first catalog; that list is usually the scheduler's own poll.

A llama-swap that does not answer lists nothing: its machine reads as not serving. An awake machine whose runtime
is stopped drops the connection rather than refusing it, so the connection gets CONNECT seconds instead of the
reply's READ and the machine reads as not serving within seconds. A machine that keeps failing is asked less
often: after the second failure in a row its next read waits 5 seconds, then 10, 20 and at most BACKOFF_MAX. A
machine its helper probe reports unreachable is not asked at all, and its last state stands until it answers.
"""
import asyncio
import logging
import time

import httpx

log = logging.getLogger("model-deck")

CONNECT = 2.0  # Seconds to open a connection; a machine on the LAN answers in milliseconds.
READ = 8.0  # Seconds for llama-swap's reply once connected.
REFRESH = 1.0  # A listed answer older than this is read again in the background.
FIRST = 0.5  # The longest a list waits for a machine's first answer.
BACKOFF, BACKOFF_MAX = 5.0, 30.0
LISTS = {"/running": "running", "/v1/models": "data"}  # Read together, so neither goes stale while only the other is listed.


def now():
    return time.monotonic()


def backoff(failures):
    """Seconds before a machine that failed failures reads in a row is asked again: one miss is retried at once."""
    # The doubling stops far past BACKOFF_MAX: a machine can stay down for days, and 2 ** 1024 outgrows a float.
    return 0.0 if failures < 2 else min(BACKOFF_MAX, BACKOFF * 2 ** min(failures - 2, 16))


class View:
    """One standalone machine's last llama-swap answers."""

    def __init__(self):
        self.paths = dict(LISTS)  # path -> the key holding its rows, for every list read
        self.rows = {}  # path -> rows of the last answer; empty while the machine is not serving
        self.at = None  # when the last answer came
        self.task = None  # the read in flight
        self.failures = 0  # reads in a row that got no answer
        self.retry = 0.0  # while failing, no read starts before this time
        self.serving = None  # whether llama-swap answered the last read; None until a read ends
        self.waited = False  # a list already waited for the first answer

    def due(self, moment):
        if self.task is not None and not self.task.done() or moment < self.retry:
            return False
        return self.at is None or moment - self.at >= REFRESH or not set(self.paths) <= set(self.rows)


async def read(http, machine, view):
    """One read of every list from machine's llama-swap. Any failure leaves the machine listing nothing."""
    paths = dict(view.paths)
    timeout = httpx.Timeout(READ, connect=CONNECT)
    replies = await asyncio.gather(*(http.get(machine["swapUrl"] + path, timeout=timeout) for path in paths), return_exceptions=True)
    rows, problem = {}, None
    for (path, key), reply in zip(paths.items(), replies):
        if isinstance(reply, BaseException):
            problem = problem or reply
            continue
        try:
            reply.raise_for_status()
            value = reply.json().get(key, [])
            if not isinstance(value, list):
                raise ValueError(f"{path} sent no list")
            rows[path] = value
        except Exception as exc:
            problem = problem or exc
    if problem is None:
        if view.serving is False:
            log.info("%s: llama-swap answers again.", machine["name"])
        view.rows, view.at, view.serving, view.failures, view.retry = rows, now(), True, 0, 0.0
        return
    if view.serving is not False:
        log.info("%s: llama-swap does not answer (%s); its models are unavailable until it does.", machine["name"], type(problem).__name__)
    view.failures += 1
    view.rows, view.at, view.serving, view.retry = {}, None, False, now() + backoff(view.failures)


async def listed(http, machines, reachable, views, path, key):
    """The rows under key in path's last answer from every machine in machines that reachable() lets be asked, in
    machine order. views keeps each machine's View by id between calls."""
    moment, first, asked = now(), [], []
    for machine in machines:
        if not reachable(machine["id"]):
            continue
        view = views.setdefault(machine["id"], View())
        asked.append(view)
        view.paths.setdefault(path, key)
        if view.due(moment):
            view.task = asyncio.create_task(read(http, machine, view))
        if view.serving is None and not view.waited and view.task is not None and not view.task.done():
            view.waited = True
            first.append(view.task)
    if first:
        await asyncio.wait(first, timeout=FIRST)
    return [row for view in asked for row in view.rows.get(path, [])]


def serving(views, machine):
    """Whether machine's llama-swap answered its last read."""
    view = views.get(machine)
    return bool(view and view.serving)


async def refresh(http, machines, reachable, views):
    """Read every reachable machine now, backoff or not, and wait for the answers. A read already in flight may have
    started before a change, so it is waited for and a new read follows it."""
    asked = [(machine, views.setdefault(machine["id"], View())) for machine in machines if reachable(machine["id"])]
    await asyncio.gather(*(view.task for _, view in asked if view.task is not None), return_exceptions=True)
    for machine, view in asked:
        view.task = asyncio.create_task(read(http, machine, view))
    await asyncio.gather(*(view.task for _, view in asked), return_exceptions=True)


async def close(views):
    """Stop the reads in flight, for a server or a test that is shutting down."""
    tasks = [view.task for view in views.values() if view.task is not None and not view.task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
