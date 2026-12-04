"""
TestSphere-AI — Pipeline worker (``python -m app.worker``).

With ``PIPELINE_EXECUTION=worker`` the API only queues pipeline runs; this
process executes them, so browser runs no longer share the API's memory and
queued runs survive API restarts or sleep.  It also runs the scheduler
(``SCHEDULER_ENABLED``), so scheduled runs keep firing while the API sleeps.

- Claim: fair across users (``claim_next``), taken with ``Store.update_if``
  (queued → running), so several workers never execute the same run.
- Heartbeat: ``heartbeat_at`` is refreshed while a run executes; a running
  run whose heartbeat is older than ``WORKER_STALE_SECONDS`` belonged to a
  worker that died, and is marked interrupted (never silently re-run: a
  half-finished run may already have created tests and executions).  The
  same write carries this process's model-call stats (``llm_stats``), which
  the admin system status shows next to the API's.
- One run at a time per worker (each needs a browser); scale by running more
  workers on separate machines.  The auto-deploy after a passing run also
  executes here, and the worker waits for it before taking the next run or
  stopping.
- Liveness: every loop pass and heartbeat touches ``WORKER_ALIVE_FILE``
  (``app.worker_alive``, the container's health check), without a
  database write.
- Polling backs off while the queue stays empty (POLL_SECONDS doubling up to
  IDLE_POLL_SECONDS) and stale runs are looked for every REAP_SECONDS: an
  idle worker costs a few thousand database reads a day, not tens of
  thousands (each query is at least one read on Firestore).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
from collections import Counter, deque
from datetime import UTC, datetime, timedelta

from agents.llm import telemetry
from app import worker_alive
from app.config import pipeline_problem, settings
from app.database.session import get_store, init_db
from app.database.store import Record, Store, StoreUnavailableError, now_iso
from app.models import PIPELINE_RUNS
from app.observability import (
    configure_logging,
    default_log_format,
    git_commit,
    init_error_reporting,
)
from app.pipeline import runner

logger = logging.getLogger("testsphere.worker")

POLL_SECONDS = float(os.getenv("WORKER_POLL_SECONDS", "5"))
IDLE_POLL_SECONDS = float(os.getenv("WORKER_IDLE_POLL_SECONDS", "60"))
REAP_SECONDS = float(os.getenv("WORKER_REAP_SECONDS", "300"))
HEARTBEAT_SECONDS = float(os.getenv("WORKER_HEARTBEAT_SECONDS", "30"))
STALE_SECONDS = worker_alive.STALE_SECONDS


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _parse(stamp: str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed and not parsed.tzinfo else parsed


FAIR_WINDOW_S = 3600.0
_served: deque[tuple[float, str | None]] = deque()  # (when, owner) of the runs this worker took lately


def reset_fairness() -> None:
    """Forget which users were served lately (tests)."""
    _served.clear()


def claim_next(db: Store, me: str) -> Record | None:
    """Atomically take the next queued run, or None when the queue is empty.

    Fair across users, not first come first served: the oldest queued run of
    the user with the least work running now or taken by this worker in the
    last hour.  One user's queue of long scheduled runs never holds up
    another user's quick check behind all of it; with one user it is plain
    oldest first."""
    queued = db.find(PIPELINE_RUNS, status="queued")
    if not queued:
        return None
    now = time.monotonic()
    while _served and now - _served[0][0] > FAIR_WINDOW_S:
        _served.popleft()
    load = Counter(owner for _, owner in _served)
    load.update(r.get("owner_uid") for r in db.find(PIPELINE_RUNS, status="running"))
    for row in sorted(queued, key=lambda r: (load[r.get("owner_uid")], r["id"])):
        stamp = now_iso()
        if db.update_if(PIPELINE_RUNS, row["id"], "status", "queued",
                        status="running", worker=me, started_at=stamp, heartbeat_at=stamp):
            _served.append((now, row.get("owner_uid")))
            return db.get(PIPELINE_RUNS, row["id"])
    return None


def reap_stale(db: Store, now: datetime | None = None) -> list[int]:
    """Mark running runs whose worker stopped sending heartbeats as interrupted."""
    now = now or datetime.now(UTC)
    reaped = []
    for row in db.find(PIPELINE_RUNS, status="running"):
        last = _parse(row.get("heartbeat_at")) or _parse(row.get("started_at"))
        if last and now - last < timedelta(seconds=STALE_SECONDS):
            continue
        error = "Interrupted: the worker running it stopped before it finished."
        if db.update_if(PIPELINE_RUNS, row["id"], "heartbeat_at", row.get("heartbeat_at"),
                        status="error", finished_at=now_iso(), error=error):
            runner.end_interrupted(db, {**row, "status": "error"}, error)
            reaped.append(row["id"])
    return reaped


def next_poll(idle_seconds: float) -> float:
    """Seconds to wait after an empty poll, given the current wait."""
    return min(max(idle_seconds * 2, POLL_SECONDS), max(IDLE_POLL_SECONDS, POLL_SECONDS))


async def _heartbeat(db: Store, run_id: int) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        worker_alive.touch()
        try:
            # The pipeline's model calls run here: the admin page reads their stats from this write
            db.update(PIPELINE_RUNS, run_id, heartbeat_at=now_iso(), llm_stats=telemetry.stats())
        except StoreUnavailableError as exc:
            logger.warning("Heartbeat for run #%s failed: %s", run_id, exc)


async def run_one(db: Store, run: Record) -> None:
    from app.pipeline import deploy

    beat = asyncio.create_task(_heartbeat(db, run["id"]))
    try:
        logger.info("Executing pipeline run #%s (%s)", run["id"], run.get("project_name"))
        result = await runner.execute_run(run["id"])
        logger.info("Pipeline run #%s finished: %s", run["id"], (result or {}).get("status"))
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
    await deploy.wait_for_deployments()  # the run's auto-deploy finishes here, never cut off


async def work(stop: asyncio.Event, db: Store | None = None) -> None:
    """Claim and execute queued runs until *stop* is set."""
    me = worker_id()
    logger.info("Worker %s polling every %ss (up to %ss while idle)", me, POLL_SECONDS, IDLE_POLL_SECONDS)
    wait, last_reap = POLL_SECONDS, float("-inf")
    loop = asyncio.get_running_loop()
    while not stop.is_set():
        worker_alive.touch()
        db_now = db or get_store()
        try:
            if loop.time() - last_reap >= REAP_SECONDS:
                last_reap = loop.time()
                if reaped := reap_stale(db_now):
                    logger.warning("Marked run(s) %s interrupted (their worker stopped)", reaped)
            run = claim_next(db_now, me)
        except StoreUnavailableError as exc:
            logger.warning("Queue check skipped (database unavailable): %s", exc)
            run = None
        if run:
            await run_one(db_now, run)
            wait = POLL_SECONDS  # more work may be queued behind it
            continue
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=wait)
        wait = next_poll(wait)


async def main() -> None:
    configure_logging(settings.LOG_LEVEL, default_log_format())
    init_error_reporting(settings.SENTRY_DSN, settings.APP_ENV, git_commit())
    if problem := pipeline_problem():
        raise SystemExit(problem)
    if settings.PIPELINE_EXECUTION != "worker":
        logger.warning("PIPELINE_EXECUTION is %r: the API also executes runs; set it to 'worker' on both "
                       "services so runs are only executed here.", settings.PIPELINE_EXECUTION)
    init_db()

    from app.netguard import check_target
    from app.pipeline import deploy

    deploy.set_executor(worker_id())
    from engine.browser import set_request_guard

    set_request_guard(check_target)  # same SSRF policy for browser runs as in the API

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # not available on Windows
            loop.add_signal_handler(sig, stop.set)

    tasks = [asyncio.create_task(work(stop))]
    if settings.SCHEDULER_ENABLED:
        from app.pipeline.scheduler import scheduler_loop

        tasks.append(asyncio.create_task(scheduler_loop()))
    await stop.wait()
    logger.info("Worker stopping: finishing the current run")
    await tasks[0]
    for task in tasks[1:]:
        task.cancel()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
