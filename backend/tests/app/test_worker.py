"""Pipeline worker: queue-only API, atomic claims, heartbeats and stale-run reaping."""

import asyncio
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from agents.llm import telemetry
from app import worker
from app.config import settings, startup_safety_problem
from app.models import PIPELINE_RUNS
from app.pipeline import runner
from app.services.project_service import ProjectService


@pytest.fixture
def worker_mode(monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_EXECUTION", "worker")


def queue_run(db, owner="u1"):
    project = ProjectService.create_project(db, name="Shop", owner_uid=owner, app_url="https://shop.example")
    return runner.create_run(db, project, trigger="manual", actor="tester")


def test_in_worker_mode_the_api_only_queues(fresh_store, worker_mode, monkeypatch):
    executed = []

    async def fake_execute(run_id, *a, **k):
        executed.append(run_id)

    monkeypatch.setattr(runner, "execute_run", fake_execute)
    project = ProjectService.create_project(fresh_store, name="Shop", owner_uid="u1", app_url="https://shop.example")

    async def go():
        run = runner.start_run(fresh_store, project, trigger="manual", actor="tester")
        await asyncio.sleep(0)
        return run

    run = asyncio.run(go())
    assert executed == []
    assert fresh_store.get(PIPELINE_RUNS, run["id"])["status"] == "queued"


def test_a_restarting_api_leaves_the_workers_runs_alone(fresh_store, worker_mode):
    run = queue_run(fresh_store)
    assert runner.recover_interrupted(fresh_store) == 0
    assert fresh_store.get(PIPELINE_RUNS, run["id"])["status"] == "queued"


def test_claims_the_oldest_queued_run_once(fresh_store):
    first, second = queue_run(fresh_store), queue_run(fresh_store)
    claimed = worker.claim_next(fresh_store, "w1")
    assert claimed["id"] == first["id"]
    assert (claimed["status"], claimed["worker"]) == ("running", "w1")
    assert claimed["heartbeat_at"]
    assert worker.claim_next(fresh_store, "w2")["id"] == second["id"]
    assert worker.claim_next(fresh_store, "w3") is None


def test_users_take_turns_instead_of_waiting_behind_one_users_queue(fresh_store):
    # Ann queued four scheduled runs; Bob's one quick check comes after them
    ann = [queue_run(fresh_store, "ann") for _ in range(4)]
    bob = queue_run(fresh_store, "bob")
    order = []
    while (run := worker.claim_next(fresh_store, "w1")) is not None:
        order.append(run["id"])
        fresh_store.update(PIPELINE_RUNS, run["id"], status="passed")  # finished before the next claim
    # Bob's run goes second, not fifth; Ann's still run in the order she queued them
    assert order == [ann[0]["id"], bob["id"], ann[1]["id"], ann[2]["id"], ann[3]["id"]]


def test_a_user_with_a_run_in_progress_waits_behind_others(fresh_store):
    ann_running = queue_run(fresh_store, "ann")
    assert worker.claim_next(fresh_store, "w1")["id"] == ann_running["id"]
    worker.reset_fairness()  # another worker, which never served Ann: it still sees her running run
    ann_next, cid = queue_run(fresh_store, "ann"), queue_run(fresh_store, "cid")
    assert worker.claim_next(fresh_store, "w2")["id"] == cid["id"]
    assert worker.claim_next(fresh_store, "w2")["id"] == ann_next["id"]


def test_concurrent_workers_never_take_the_same_run(fresh_store):
    runs = [queue_run(fresh_store) for _ in range(3)]
    taken, lock = [], threading.Lock()

    def drain(name):
        while (run := worker.claim_next(fresh_store, name)) is not None:
            with lock:
                taken.append(run["id"])

    threads = [threading.Thread(target=drain, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(taken) == [r["id"] for r in runs]  # each exactly once


def test_runs_of_a_dead_worker_are_marked_interrupted_not_rerun(fresh_store):
    stale, fresh = queue_run(fresh_store), queue_run(fresh_store)
    old = (datetime.now(UTC) - timedelta(seconds=worker.STALE_SECONDS + 60)).isoformat()
    fresh_store.update(PIPELINE_RUNS, stale["id"], status="running", heartbeat_at=old)
    fresh_store.update(PIPELINE_RUNS, fresh["id"], status="running", heartbeat_at=datetime.now(UTC).isoformat())

    assert worker.reap_stale(fresh_store) == [stale["id"]]
    reaped = fresh_store.get(PIPELINE_RUNS, stale["id"])
    assert reaped["status"] == "error" and "worker" in reaped["error"]
    assert fresh_store.get(PIPELINE_RUNS, fresh["id"])["status"] == "running"


def test_the_worker_loop_executes_queued_runs(fresh_store, monkeypatch):
    run = queue_run(fresh_store)
    stop = asyncio.Event()

    async def fake_execute(run_id, *a, **k):
        fresh_store.update(PIPELINE_RUNS, run_id, status="passed")
        stop.set()
        return fresh_store.get(PIPELINE_RUNS, run_id)

    monkeypatch.setattr(runner, "execute_run", fake_execute)
    monkeypatch.setattr(worker, "POLL_SECONDS", 0.05)
    asyncio.run(asyncio.wait_for(worker.work(stop, fresh_store), timeout=5))
    done = fresh_store.get(PIPELINE_RUNS, run["id"])
    assert done["status"] == "passed" and done["worker"] == worker.worker_id()


def test_an_unknown_execution_mode_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_EXECUTION", "threads")
    assert "PIPELINE_EXECUTION" in startup_safety_problem()


def test_worker_mode_requires_a_shared_database(monkeypatch):
    monkeypatch.setattr(settings, "PIPELINE_EXECUTION", "worker")
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "local")
    assert "share" in startup_safety_problem()
    monkeypatch.setattr(settings, "DATABASE_BACKEND", "firestore")
    assert startup_safety_problem() is None


def test_a_reaped_run_closes_its_stages_and_updates_the_project(fresh_store):
    from app.models import PROJECTS

    run = queue_run(fresh_store)
    old = (datetime.now(UTC) - timedelta(seconds=worker.STALE_SECONDS + 60)).isoformat()
    stages = [dict(s) for s in run["stages"]]
    stages[0]["status"] = "running"
    fresh_store.update(PIPELINE_RUNS, run["id"], status="running", heartbeat_at=old, stages=stages)

    worker.reap_stale(fresh_store)

    reaped = fresh_store.get(PIPELINE_RUNS, run["id"])
    assert reaped["stages"][0]["status"] == "failed"
    assert not [s for s in reaped["stages"] if s["status"] in ("running", "pending")]
    assert fresh_store.get(PROJECTS, run["project_id"])["last_run_status"] == "error"


def test_an_idle_worker_polls_less_and_less(monkeypatch):
    monkeypatch.setattr(worker, "POLL_SECONDS", 5)
    monkeypatch.setattr(worker, "IDLE_POLL_SECONDS", 60)
    waits, wait = [], 5
    for _ in range(6):
        wait = worker.next_poll(wait)
        waits.append(wait)
    assert waits == [10, 20, 40, 60, 60, 60]
    # a day of idling: a few thousand queries instead of about 35,000
    assert 86_400 / 60 + 86_400 / worker.REAP_SECONDS < 2_000


def test_the_worker_waits_for_the_runs_deployment(fresh_store, monkeypatch):
    from app.pipeline import deploy

    finished = []

    async def fake_execute(run_id, *a, **k):
        async def deployment():
            await asyncio.sleep(0.05)
            finished.append("deploy")

        task = asyncio.get_running_loop().create_task(deployment())
        deploy._tasks.add(task)
        task.add_done_callback(deploy._tasks.discard)
        return {"status": "passed"}

    monkeypatch.setattr(runner, "execute_run", fake_execute)
    queue_run(fresh_store)
    asyncio.run(worker.run_one(fresh_store, worker.claim_next(fresh_store, "w")))
    assert finished == ["deploy"]


def test_the_alive_file_tells_the_health_check_whether_the_loop_runs(tmp_path, monkeypatch):
    from app import worker_alive

    monkeypatch.setattr(worker_alive, "ALIVE_FILE", str(tmp_path / "alive"))
    assert not worker_alive.is_alive()  # never started
    worker_alive.touch()
    assert worker_alive.is_alive()
    assert not worker_alive.is_alive(now=time.time() + worker_alive.STALE_SECONDS + 1)  # loop stopped


def test_health_reports_a_stalled_worker(fresh_store, worker_mode, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api import health
    from app.main import app

    def body():
        health._queue_state["checked_at"] = 0.0
        return TestClient(app).get("/api/health").json()

    first = body()
    assert first["worker"] == "ok" and first["queued"] == 0 and first["status"] == "ok"
    run = queue_run(fresh_store)
    assert body()["worker"] == "ok" and body()["queued"] == 1  # just queued: a worker has time to take it

    old = (datetime.now(UTC) - timedelta(seconds=2 * worker.IDLE_POLL_SECONDS + 5)).isoformat()
    fresh_store.update(PIPELINE_RUNS, run["id"], created_at=old)
    stalled = body()
    assert stalled["worker"] == "stalled" and stalled["status"] == "degraded"

    fresh_store.insert(PIPELINE_RUNS, status="running", project_id=run["project_id"])  # busy, not stalled
    assert body()["worker"] == "ok"
    health._queue_state["checked_at"] = 0.0


def test_a_run_cancelled_while_the_worker_executes_it_stops_and_stays_cancelled(fresh_store, monkeypatch):
    queue_run(fresh_store)
    run = worker.claim_next(fresh_store, "w1")
    reached, side_effects = [], []

    async def fake_execute(state, *a, **k):
        first = state.doc["stages"][0]["key"]
        state.stage(first, "running")
        runner.cancel_run(fresh_store, fresh_store.get(PIPELINE_RUNS, run["id"]))  # the API, in another process
        state.stage(first, "done")  # the worker's next save notices
        reached.append("after cancel")
        state.save(status="passed")

    async def record(*a, **k):
        side_effects.append("notify")

    monkeypatch.setattr(runner, "_execute", fake_execute)
    monkeypatch.setattr(runner, "notify_run", record)
    monkeypatch.setattr(runner, "report_commit_status", lambda *a, **k: side_effects.append("commit status"))
    monkeypatch.setattr(runner, "_deploy_if_green", lambda *a, **k: side_effects.append("deploy"))

    finished = asyncio.run(runner.execute_run(run["id"]))
    assert finished["status"] == "cancelled"
    assert (reached, side_effects) == ([], [])
    assert finished["stages"][0]["status"] == "failed"  # closed by the cancel, not marked done


def test_the_heartbeat_carries_the_workers_llm_stats(fresh_store, monkeypatch):
    """Pipeline calls run in the worker: its heartbeat is how the admin page sees them (no extra write)."""
    monkeypatch.setattr(worker, "HEARTBEAT_SECONDS", 0.05)
    telemetry.reset()
    telemetry.record(telemetry.CallRecord("groq", "m", 1200, 0, 0, 0, "stop", "ok"))
    run = queue_run(fresh_store)

    async def beat_once():
        beat = asyncio.create_task(worker._heartbeat(fresh_store, run["id"]))
        await asyncio.sleep(0.3)
        beat.cancel()

    try:
        asyncio.run(beat_once())
        assert fresh_store.get(PIPELINE_RUNS, run["id"])["llm_stats"] == telemetry.stats()
    finally:
        telemetry.reset()
