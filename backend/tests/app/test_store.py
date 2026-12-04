"""
Contract tests for every ``Store`` backend.

The same behaviour is required of MemoryStore, LocalStore (JSON file) and
PostgresStore.  PostgreSQL runs only when a database is available
(``TEST_POSTGRES_URL``, e.g. postgresql://postgres:ci@127.0.0.1:5432/shop; CI
starts one).  Its tables are created there and emptied around every test.
"""

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.database.store import (
    LocalStore,
    MemoryStore,
    PostgresStore,
    Record,
    StoreUnavailableError,
    create_store,
    describe_postgres_error,
)

BACKENDS = ["memory", "local", "postgres"]


def _postgres_store() -> PostgresStore:
    url = os.getenv("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("No PostgreSQL to test against (set TEST_POSTGRES_URL)")
    s = PostgresStore(url, max_size=10)
    s.ensure_schema()
    s.clear()
    return s


@pytest.fixture(params=BACKENDS)
def store(request, tmp_path: Path):
    if request.param == "memory":
        yield MemoryStore()
    elif request.param == "local":
        yield LocalStore(tmp_path / "db.json")
    else:
        s = _postgres_store()
        yield s
        s.clear()
        s.close()


# ── Contract ──────────────────────────────────────────────────


def test_insert_assigns_increasing_ids_and_timestamps(store) -> None:
    a = store.insert("projects", name="A")
    b = store.insert("projects", name="B")
    assert (a.id, b.id) == (1, 2)
    assert isinstance(a, Record) and a.name == "A"
    assert datetime.fromisoformat(a.created_at).tzinfo is not None
    assert a.created_at == a.updated_at


def test_ids_are_per_collection(store) -> None:
    store.insert("projects", name="P")
    assert store.insert("applications", name="A", project_id=1).id == 1


def test_get_returns_none_for_missing_and_bad_ids(store) -> None:
    assert store.get("projects", 99) is None
    assert store.get("projects", "not-a-number") is None


def test_find_filters_orders_and_limits(store) -> None:
    for i, project in enumerate([1, 2, 1, 1]):
        store.insert("applications", name=f"app{i}", project_id=project, rank=10 - i)
    assert [r.name for r in store.find("applications", project_id=1)] == ["app0", "app2", "app3"]
    assert [r.name for r in store.find("applications", project_id=1, order_by="rank")] == ["app3", "app2", "app0"]
    assert [r.id for r in store.find("applications", order_by="id", descending=True, limit=2)] == [4, 3]
    assert store.find_one("applications", name="app2").project_id == 1
    assert store.find_one("applications", name="nope") is None


def test_find_handles_none_values(store) -> None:
    store.insert("security_findings", key="k1", retest_result=None)
    store.insert("security_findings", key="k2", retest_result="pass")
    assert [r.key for r in store.find("security_findings", retest_result="pass")] == ["k2"]


def test_update_merges_and_bumps_updated_at(store) -> None:
    rec = store.insert("test_executions", test_case_id=1, status="PENDING", duration_ms=None)
    updated = store.update("test_executions", rec.id, status="PASSED", duration_ms=12,
                           completed_at=datetime(2026, 10, 21, 7, 0, tzinfo=UTC))
    assert (updated.status, updated.duration_ms, updated.test_case_id) == ("PASSED", 12, 1)
    assert updated.completed_at == "2026-10-21T07:00:00+00:00"   # datetimes stored as ISO UTC
    assert updated.updated_at >= rec.updated_at
    assert store.get("test_executions", rec.id).status == "PASSED"
    assert store.update("test_executions", 999, status="X") is None


def test_delete_and_delete_where(store) -> None:
    a = store.insert("test_executions", test_case_id=1)
    store.insert("test_executions", test_case_id=1)
    keep = store.insert("test_executions", test_case_id=2)
    assert store.delete("test_executions", a.id) is True
    assert store.delete("test_executions", a.id) is False
    removed = store.delete_where("test_executions", test_case_id=1)
    assert len(removed) == 1
    assert [r.id for r in store.find("test_executions")] == [keep.id]


def test_returned_records_are_copies(store) -> None:
    rec = store.insert("projects", name="A")
    rec["name"] = "mutated locally"
    assert store.get("projects", rec.id).name == "A"


def test_clear_and_ping(store) -> None:
    store.insert("projects", name="A")
    store.ping()
    store.clear()
    assert store.find("projects") == []
    assert store.insert("projects", name="B").id == 1  # counters reset too


# ── Backend specifics ─────────────────────────────────────────


def test_local_store_persists_across_restarts(tmp_path: Path) -> None:
    path = tmp_path / "db.json"
    first = LocalStore(path)
    first.insert("projects", name="Kept")
    second = LocalStore(path)
    assert second.get("projects", 1).name == "Kept"
    assert second.insert("projects", name="Next").id == 2


def test_local_store_writes_atomically(tmp_path: Path) -> None:
    path = tmp_path / "db.json"
    LocalStore(path).insert("projects", name="A")
    assert json.loads(path.read_text(encoding="utf-8"))["data"]["projects"]["1"]["name"] == "A"
    assert not path.with_suffix(".tmp").exists()


def test_local_store_reports_corrupt_file(tmp_path: Path) -> None:
    path = tmp_path / "db.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(StoreUnavailableError, match="unreadable"):
        LocalStore(path)


def test_memory_store_is_thread_safe() -> None:
    store = MemoryStore()
    threads = [threading.Thread(target=lambda: [store.insert("audit_events", n=i) for i in range(50)]) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = [r.id for r in store.find("audit_events")]
    assert len(ids) == 400 and len(set(ids)) == 400


def test_unknown_backend_is_reported() -> None:
    with pytest.raises(StoreUnavailableError, match="Unknown DATABASE_BACKEND"):
        create_store("mongodb", local_path="x")


def test_firestore_is_refused_with_the_way_forward() -> None:
    with pytest.raises(StoreUnavailableError, match="no longer supported.*DATABASE_URL"):
        create_store("firestore", local_path="x")


def test_the_schema_in_the_code_is_schema_sql() -> None:
    from pathlib import Path

    from app.database import store

    # ensure_schema() runs store.SCHEMA; schema.sql is what gets applied by hand
    assert store.SCHEMA == (Path(store.__file__).with_name("schema.sql")).read_text(encoding="utf-8")


def test_postgres_without_a_url_says_what_to_set() -> None:
    with pytest.raises(StoreUnavailableError, match="DATABASE_URL is empty"):
        create_store("postgres", local_path="x", database_url=None)


@pytest.mark.parametrize(("error", "expected"), [
    ('OperationalError: connection failed: FATAL:  password authentication failed for user "postgres"', "password"),
    ("OperationalError: FATAL:  Tenant or user not found", "postgres.<project-ref>"),
    ("OperationalError: connection to server at \"2406:da1c::1\", port 5432 failed: Network is unreachable",
     "Session pooler"),
    ("OperationalError: could not translate host name \"db.nope.supabase.co\" to address", "does not exist"),
    ("OperationalError: FATAL:  (EMAXCONNSESSION) MaxClientsInSessionMode: max clients reached", "DB_POOL_MAX"),
    ('UndefinedTable: relation "public.documents" does not exist', "schema.sql"),
    ("PoolTimeout: couldn't get a connection after 15.00 sec", "did not respond"),
    ("ProgrammingError: invalid dsn: missing \"=\" after \"nonsense\"", "not a valid PostgreSQL connection string"),
])
def test_postgres_errors_are_explained(error: str, expected: str) -> None:
    assert expected in describe_postgres_error(Exception(error))


def test_postgres_error_messages_never_repeat_the_url() -> None:
    secret = "postgresql://postgres.ref:hunter2@aws-0.pooler.supabase.com:5432/postgres"
    assert "hunter2" not in describe_postgres_error(Exception(f"invalid dsn: {secret}"))


def test_update_if_applies_only_while_the_field_is_unchanged(store) -> None:
    row = store.insert("projects", name="p", next_run_at="t1")
    assert store.update_if("projects", row["id"], "next_run_at", "t1", next_run_at="t2") is True
    assert store.update_if("projects", row["id"], "next_run_at", "t1", next_run_at="t3") is False
    assert store.get("projects", row["id"])["next_run_at"] == "t2"
    assert store.update_if("projects", 999, "next_run_at", "t2", next_run_at="t4") is False


def test_update_if_treats_a_missing_field_as_none(store) -> None:
    row = store.insert("projects", name="p")
    assert store.update_if("projects", row["id"], "next_run_at", None, next_run_at="t1") is True
    assert store.get("projects", row["id"])["next_run_at"] == "t1"


def test_concurrent_inserts_get_unique_ids_in_every_collection(store) -> None:
    ids: dict[str, list[int]] = {"projects": [], "audit_events": []}
    lock = threading.Lock()

    def add(collection: str) -> None:
        row = store.insert(collection, name="x")
        with lock:
            ids[collection].append(row["id"])

    threads = [threading.Thread(target=add, args=(c,)) for c in ids for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for collection, got in ids.items():
        assert sorted(got) == list(range(1, 11)), collection


def test_concurrent_update_if_has_exactly_one_winner(store) -> None:
    row = store.insert("projects", name="p", next_run_at="t0")
    wins = []

    def claim(n):
        if store.update_if("projects", row["id"], "next_run_at", "t0", next_run_at=f"claimed-{n}"):
            wins.append(n)

    threads = [threading.Thread(target=claim, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1
    assert store.get("projects", row["id"])["next_run_at"] == f"claimed-{wins[0]}"


def test_find_at_most_reads_only_documents_at_or_below_the_value(store) -> None:
    store.insert("projects", name="past", next_run_at="2026-01-01T00:00:00+00:00")
    store.insert("projects", name="now", next_run_at="2026-01-02T00:00:00+00:00")
    store.insert("projects", name="future", next_run_at="2026-01-03T00:00:00+00:00")
    store.insert("projects", name="unscheduled")
    store.insert("projects", name="cleared", next_run_at=None)
    found = store.find_at_most("projects", "next_run_at", "2026-01-02T00:00:00+00:00")
    assert sorted(p["name"] for p in found) == ["now", "past"]


def test_count_matches_find(store) -> None:
    for status in ("PASSED", "PASSED", "FAILED"):
        store.insert("test_executions", status=status, owner_uid="u1")
    store.insert("test_executions", status="PASSED", owner_uid="u2")
    assert store.count("test_executions", status="PASSED", owner_uid="u1") == 2
    assert store.count("test_executions", owner_uid="u1") == 3
    assert store.count("test_executions", owner_uid="nobody") == 0


def test_filtered_newest_first_with_limit(store) -> None:
    """Numeric id order, not string order: id 10 is newer than id 9."""
    for n in range(12):
        store.insert("test_executions", status="PASSED", owner_uid="u1" if n % 2 == 0 else "u2", n=n)
    newest = store.find("test_executions", order_by="id", descending=True, limit=3, owner_uid="u1")
    assert [r["n"] for r in newest] == [10, 8, 6]


# ── PostgreSQL specifics (TEST_POSTGRES_URL) ──────────────────


@pytest.fixture
def pg():
    s = _postgres_store()
    yield s
    s.clear()
    s.close()


def test_postgres_filters_match_nested_values_exactly(pg) -> None:
    pg.insert("projects", name="a", tags=["x"], settings={"k": 1})
    pg.insert("projects", name="b", tags="x")
    assert [r.name for r in pg.find("projects", tags="x")] == ["b"]  # an array holding "x" is not "x"
    assert [r.name for r in pg.find("projects", tags=["x"])] == ["a"]
    assert [r.name for r in pg.find("projects", settings={"k": 1})] == ["a"]
    assert pg.count("projects", tags=["x"]) == 1


def test_postgres_orders_by_a_field_like_the_memory_store(pg) -> None:
    mem = MemoryStore()
    for rank in (3, None, 1, 2, None):
        pg.insert("projects", rank=rank)
        mem.insert("projects", rank=rank)
    for descending in (False, True):
        assert ([r.id for r in pg.find("projects", order_by="rank", descending=descending)]
                == [r.id for r in mem.find("projects", order_by="rank", descending=descending)])


def test_postgres_ids_continue_after_a_migration_sets_the_counter(pg) -> None:
    pg._run("insert into public.documents (collection, id, doc) values ('projects', 41, '{\"id\": 41}')")
    pg._run("insert into public.document_counters (collection, last_id) values ('projects', 41)")
    assert pg.insert("projects", name="next").id == 42


def test_postgres_delete_where_returns_what_it_removed(pg) -> None:
    for owner in ("u1", "u2", "u1"):
        pg.insert("api_tokens", owner_uid=owner)
    assert [r.id for r in pg.delete_where("api_tokens", owner_uid="u1")] == [1, 3]
    assert [r.owner_uid for r in pg.find("api_tokens")] == ["u2"]


def test_postgres_keeps_nested_datetimes_as_iso_strings(pg) -> None:
    from datetime import UTC, datetime

    row = pg.insert("pipeline_runs", stages={"started": datetime(2026, 12, 5, 1, 2, 3, tzinfo=UTC)})
    assert pg.get("pipeline_runs", row.id).stages == {"started": "2026-12-05T01:02:03+00:00"}


def test_postgres_unreachable_database_raises_store_error() -> None:
    s = PostgresStore("postgresql://nobody:x@127.0.0.1:1/none?connect_timeout=1", max_size=1)
    s._pool.timeout = 2
    try:
        with pytest.raises(StoreUnavailableError):
            s.ping()
    finally:
        s.close()
