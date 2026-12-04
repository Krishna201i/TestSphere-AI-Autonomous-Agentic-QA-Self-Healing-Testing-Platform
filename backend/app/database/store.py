"""
TestSphere-AI — Document store.

All persistence goes through ``Store``: named collections of JSON-like
documents with integer ids, equality filters and simple ordering.  Three
backends implement it:

- ``PostgresStore``  — PostgreSQL (production: Supabase), via psycopg.
- ``LocalStore``     — a JSON file on disk, for offline local development.
- ``MemoryStore``    — in-process dicts, for tests.

Documents are returned as ``Record`` (a dict with attribute access).
Timestamps are stored as ISO 8601 UTC strings, which sort correctly and
serialize the same way on every backend.

Backend failures (unreachable, bad credentials, missing tables) raise
``StoreUnavailableError`` with a human-readable message; the API turns that
into a 503.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("testsphere.store")

COLLECTIONS = (
    "projects", "applications", "test_cases", "test_executions",
    "security_findings", "audit_events", "codebase_blueprints", "agent_memory",
    "users", "pipeline_runs",
)


class StoreUnavailableError(RuntimeError):
    """The storage backend cannot be reached or used; message says why."""


class Record(dict):
    """A stored document: a dict whose keys can also be read as attributes."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def to_iso(value: Any) -> Any:
    """Normalize datetimes to ISO UTC strings (naive datetimes are taken as UTC)."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()
    return value


def _clean(data: dict) -> dict:
    return {k: to_iso(v) for k, v in data.items()}


def _sort_and_limit(rows: list[Record], order_by: str | None, descending: bool, limit: int | None) -> list[Record]:
    key = order_by or "id"
    rows.sort(key=lambda r: (r.get(key) is None, r.get(key) if r.get(key) is not None else 0), reverse=descending)
    return rows[:limit] if limit else rows


class Store(ABC):
    """Collection-of-documents storage interface."""

    name = "abstract"

    # ── Backend primitives ────────────────────────────────────

    @abstractmethod
    def _create(self, collection: str, data: dict) -> Record: ...

    @abstractmethod
    def get(self, collection: str, doc_id: int) -> Record | None: ...

    @abstractmethod
    def find(self, collection: str, *, order_by: str | None = None, descending: bool = False,
             limit: int | None = None, **equals: Any) -> list[Record]: ...

    @abstractmethod
    def find_at_most(self, collection: str, field: str, value: Any) -> list[Record]:
        """Documents whose *field* is set and <= *value* (documents without it are not read)."""

    @abstractmethod
    def _update(self, collection: str, doc_id: int, changes: dict) -> Record | None: ...

    @abstractmethod
    def _update_if(self, collection: str, doc_id: int, field: str, expected: Any, changes: dict) -> bool: ...

    @abstractmethod
    def delete(self, collection: str, doc_id: int) -> bool: ...

    @abstractmethod
    def ping(self) -> None:
        """Raise ``StoreUnavailableError`` if the backend is not usable."""

    @abstractmethod
    def clear(self) -> None:
        """Delete every document (tests and resets)."""

    # ── Helpers shared by all backends ────────────────────────

    def insert(self, collection: str, **fields: Any) -> Record:
        stamp = now_iso()
        data = {"created_at": stamp, "updated_at": stamp, **_clean(fields)}
        return self._create(collection, data)

    def update(self, collection: str, doc_id: int, **changes: Any) -> Record | None:
        return self._update(collection, doc_id, {**_clean(changes), "updated_at": now_iso()})

    def update_if(self, collection: str, doc_id: int, field: str, expected: Any, **changes: Any) -> bool:
        """Atomically apply *changes* only if *field* still equals *expected*
        (a missing field counts as None).  False when someone changed it first."""
        return self._update_if(collection, doc_id, field, expected, {**_clean(changes), "updated_at": now_iso()})

    def count(self, collection: str, **equals: Any) -> int:
        """Number of documents matching *equals* (backends may count without reading them)."""
        return len(self.find(collection, **equals))

    def find_one(self, collection: str, **equals: Any) -> Record | None:
        rows = self.find(collection, limit=1, **equals)
        return rows[0] if rows else None

    def delete_where(self, collection: str, **equals: Any) -> list[Record]:
        rows = self.find(collection, **equals)
        for row in rows:
            self.delete(collection, row["id"])
        return rows


# ---------------------------------------------------------------------------
# In-memory / local JSON backends
# ---------------------------------------------------------------------------


class MemoryStore(Store):
    """Thread-safe in-process store (tests)."""

    name = "memory"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._data: dict[str, dict[int, dict]] = {c: {} for c in COLLECTIONS}
        self._next: dict[str, int] = {c: 1 for c in COLLECTIONS}

    def _table(self, collection: str) -> dict[int, dict]:
        if collection not in self._data:
            self._data[collection] = {}
            self._next[collection] = 1
        return self._data[collection]

    def _persist(self) -> None:  # LocalStore writes to disk
        pass

    def _create(self, collection: str, data: dict) -> Record:
        with self._lock:
            table = self._table(collection)
            doc_id = self._next[collection]
            self._next[collection] = doc_id + 1
            table[doc_id] = {"id": doc_id, **copy.deepcopy(data)}
            self._persist()
            return Record(copy.deepcopy(table[doc_id]))

    def get(self, collection: str, doc_id: int) -> Record | None:
        with self._lock:
            doc = self._table(collection).get(_as_int(doc_id))
            return Record(copy.deepcopy(doc)) if doc else None

    def find(self, collection, *, order_by=None, descending=False, limit=None, **equals):
        with self._lock:
            rows = [Record(copy.deepcopy(d)) for d in self._table(collection).values()
                    if all(d.get(k) == v for k, v in equals.items())]
        return _sort_and_limit(rows, order_by, descending, limit)

    def find_at_most(self, collection, field, value):
        with self._lock:
            return [Record(copy.deepcopy(d)) for d in self._table(collection).values()
                    if d.get(field) is not None and d[field] <= value]

    def _update(self, collection, doc_id, changes):
        with self._lock:
            doc = self._table(collection).get(_as_int(doc_id))
            if doc is None:
                return None
            doc.update(copy.deepcopy(changes))
            self._persist()
            return Record(copy.deepcopy(doc))

    def _update_if(self, collection, doc_id, field, expected, changes):
        with self._lock:
            doc = self._table(collection).get(_as_int(doc_id))
            if doc is None or doc.get(field) != expected:
                return False
            doc.update(copy.deepcopy(changes))
            self._persist()
            return True

    def delete(self, collection, doc_id):
        with self._lock:
            removed = self._table(collection).pop(_as_int(doc_id), None) is not None
            if removed:
                self._persist()
            return removed

    def ping(self) -> None:
        return None

    def clear(self) -> None:
        with self._lock:
            self._data = {c: {} for c in COLLECTIONS}
            self._next = {c: 1 for c in COLLECTIONS}
            self._persist()


class LocalStore(MemoryStore):
    """``MemoryStore`` persisted to a JSON file (offline local development)."""

    name = "local"

    def __init__(self, path: str | Path) -> None:
        super().__init__()
        self._path = Path(path)
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                for coll, docs in raw.get("data", {}).items():
                    self._data[coll] = {int(k): v for k, v in docs.items()}
                self._next.update({k: int(v) for k, v in raw.get("next", {}).items()})
            except (OSError, ValueError) as exc:
                raise StoreUnavailableError(f"Local database file {self._path} is unreadable: {exc}") from exc

    def _persist(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        payload = {"data": {c: {str(k): v for k, v in t.items()} for c, t in self._data.items()}, "next": self._next}
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self._path)  # atomic: never leaves a half-written file


def _as_int(doc_id: Any) -> int:
    try:
        return int(doc_id)
    except (TypeError, ValueError):
        return -1


# ---------------------------------------------------------------------------
# PostgreSQL backend (Supabase)
# ---------------------------------------------------------------------------

# The document store's schema: the same text as schema.sql, which is what you apply
# by hand (a test keeps the two identical).  Kept in the code so ensure_schema()
# only ever runs fixed SQL.
SCHEMA = """-- TestSphere-AI — PostgreSQL schema for the document store (app/database/store.py: PostgresStore).
--
-- Every collection (projects, test_executions, users, ...) lives in one table:
-- a row per document, keyed by (collection, id), the document itself as JSONB.
-- Ids are integers counted per collection (document_counters), so the ids the
-- dashboard shows and links to never change, Firestore's included.
--
-- Idempotent: safe to run again.  Applied to Supabase as the migration
-- "testsphere_document_store".  PostgresStore.ensure_schema() runs the same SQL
-- from store.py (SCHEMA; tests/app/test_store.py keeps the two identical).
--
-- Only the backend reads and writes these tables, connecting as the database
-- owner (DATABASE_URL).  Row level security is on with no policies, and the
-- Supabase API roles get no privileges, so the public (publishable) key the
-- dashboard holds can never reach them through the Data API.

create table if not exists public.documents (
    collection text   not null,
    id         bigint not null,
    doc        jsonb  not null,
    primary key (collection, id)
);

-- Equality filters (find / count) are JSONB containment: doc @> '{"owner_uid": "..."}'
create index if not exists documents_doc_idx on public.documents using gin (doc jsonb_path_ops);
-- Nearly every query is limited to one account
create index if not exists documents_owner_idx on public.documents (collection, (doc ->> 'owner_uid'));

create table if not exists public.document_counters (
    collection text   primary key,
    last_id    bigint not null default 0
);

alter table public.documents enable row level security;
alter table public.document_counters enable row level security;

do $$
declare
    api_role text;
begin
    foreach api_role in array array['anon', 'authenticated'] loop
        if exists (select 1 from pg_roles where rolname = api_role) then
            execute format('revoke all on public.documents, public.document_counters from %I', api_role);
        end if;
    end loop;
end
$$;
"""


def describe_postgres_error(exc: BaseException) -> str:
    """Readable cause + fix for PostgreSQL / Supabase connection failures (never the URL itself)."""
    text = f"{type(exc).__name__}: {exc}"
    lower = text.lower()
    if "password authentication failed" in lower:
        return ("The database rejected the password in DATABASE_URL. Copy the connection string again from "
                "Supabase → Connect (or reset the database password under Project settings → Database).")
    if "tenant or user not found" in lower:
        return ("The Supabase pooler does not know this user. In DATABASE_URL the user must be "
                "postgres.<project-ref>, exactly as Supabase → Connect shows it.")
    if "network is unreachable" in lower or "cannot assign requested address" in lower:
        return ("The database host is not reachable over IPv4. Use the Session pooler connection string "
                "(Supabase → Connect → Session pooler): the direct db.<ref>.supabase.co address is IPv6-only.")
    if ("could not translate host name" in lower or "name or service not known" in lower
            or "nodename nor servname" in lower or "getaddrinfo failed" in lower):
        return "DATABASE_URL names a host that does not exist. Copy the connection string again from Supabase → Connect."
    if "maxclientsinsessionmode" in lower or "too many connections" in lower or "remaining connection slots" in lower:
        return ("The database has no free connections. Lower DB_POOL_MAX, or use the Transaction pooler "
                "(port 6543) in DATABASE_URL.")
    if 'relation "public.documents" does not exist' in lower or 'relation "documents" does not exist' in lower:
        return ("The database has no TestSphere tables yet. Apply backend/app/database/schema.sql "
                "(Supabase → SQL editor), then retry.")
    if "ssl" in lower and ("required" in lower or "refused" in lower):
        return "The database requires SSL. Add ?sslmode=require to DATABASE_URL."
    if "timeout" in lower or "timed out" in lower or "couldn't get a connection" in lower:
        return "The database did not respond in time. Check the server's internet connection and DATABASE_URL."
    if "connection refused" in lower:
        return "Nothing is listening at DATABASE_URL's host and port. Check the connection string."
    if "missing" in lower and "conninfo" in lower or "invalid dsn" in lower or "invalid connection option" in lower:
        return "DATABASE_URL is not a valid PostgreSQL connection string (postgresql://user:password@host:port/db)."
    return "The backend could not use the database (check DATABASE_URL and that the project is not paused)."


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return to_iso(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=_json_default)


class PostgresStore(Store):
    """PostgreSQL backend (Supabase in production).

    One table holds every collection (``documents``: collection, id, doc
    JSONB); see schema.sql.  Ids are claimed from a per-collection counter
    row in the same statement as the insert, so they are unique and never
    reused.  Equality filters are JSONB containment, served by a GIN index;
    ``update_if`` is a single conditional UPDATE, so under contention
    exactly one caller wins.
    """

    name = "postgres"

    def __init__(self, dsn: str, *, max_size: int = 5) -> None:
        try:
            from psycopg_pool import ConnectionPool
        except ImportError as exc:  # pragma: no cover - dependency is in requirements
            raise StoreUnavailableError("psycopg-pool is not installed on the server.") from exc
        # prepare_threshold=None: Supabase's transaction pooler (port 6543)
        # cannot keep prepared statements between transactions
        self._pool = ConnectionPool(
            dsn, min_size=1, max_size=max(1, max_size), open=False, timeout=15,
            kwargs={"autocommit": True, "prepare_threshold": None, "connect_timeout": 10},
            check=ConnectionPool.check_connection, name="testsphere-store",
        )
        try:
            self._pool.open(wait=False)
        except Exception as exc:
            raise StoreUnavailableError(describe_postgres_error(exc)) from exc

    @classmethod
    def from_settings(cls, dsn: str | None, *, max_size: int = 5) -> PostgresStore:
        if not dsn:
            raise StoreUnavailableError(
                "DATABASE_BACKEND is postgres but DATABASE_URL is empty. Set it to the Supabase Session pooler "
                "connection string (Supabase → Connect).")
        return cls(dsn, max_size=max_size)

    def close(self) -> None:
        self._pool.close()

    def _run(self, sql: str, params: tuple | list = (), *, fetch: str | None = None) -> Any:
        """Execute *sql*; fetch "one" / "all" rows, or the row count."""
        try:
            with self._pool.connection() as conn, conn.cursor() as cur:
                cur.execute(sql, params or None)  # None: a literal % in the SQL is not a placeholder
                if fetch == "one":
                    return cur.fetchone()
                if fetch == "all":
                    return cur.fetchall()
                return cur.rowcount
        except StoreUnavailableError:
            raise
        except Exception as exc:
            # Never log the statement's parameters (documents can hold personal data)
            logger.error("Database error: %s", (str(exc).splitlines() or [repr(exc)])[0][:300])  # noqa: TRY400 - re-raised: the caller logs the stack
            raise StoreUnavailableError(describe_postgres_error(exc)) from exc

    @staticmethod
    def _jsonb(value: Any) -> Any:
        from psycopg.types.json import Jsonb

        return Jsonb(value, dumps=_dumps)

    def _where(self, collection: str, equals: dict[str, Any]) -> tuple[str, list[Any]]:
        """WHERE clause matching *equals* the way MemoryStore does (a missing field equals None)."""
        clauses, params = ["collection = %s"], [collection]
        contained = {k: v for k, v in equals.items() if v is not None and not isinstance(v, (dict, list))}
        if contained:
            clauses.append("doc @> %s")
            params.append(self._jsonb(contained))
        for field, value in equals.items():
            if value is None:
                clauses.append("coalesce(doc -> %s::text, 'null'::jsonb) = 'null'::jsonb")
                params.append(field)
            elif isinstance(value, (dict, list)):
                clauses.append("doc -> %s::text = %s")
                params.extend([field, self._jsonb(value)])
        return " and ".join(clauses), params

    @staticmethod
    def _record(row: Any) -> Record | None:
        return Record(row[0]) if row else None

    # ── Primitives ────────────────────────────────────────────

    def ensure_schema(self) -> None:
        """Create the tables and indexes if they are missing (schema.sql; idempotent)."""
        self._run(SCHEMA)

    def _create(self, collection, data):
        row = self._run(
            """
            with claimed as (
                insert into public.document_counters as c (collection, last_id) values (%s, 1)
                on conflict (collection) do update set last_id = c.last_id + 1
                returning last_id
            )
            insert into public.documents (collection, id, doc)
            select %s, claimed.last_id, %s || jsonb_build_object('id', claimed.last_id) from claimed
            returning doc
            """,
            (collection, collection, self._jsonb(data)), fetch="one")
        return self._record(row)

    def get(self, collection, doc_id):
        row = self._run("select doc from public.documents where collection = %s and id = %s",
                        (collection, _as_int(doc_id)), fetch="one")
        return self._record(row)

    def find(self, collection, *, order_by=None, descending=False, limit=None, **equals):
        where, params = self._where(collection, equals)
        direction = "desc" if descending else "asc"  # asc: nulls last, desc: nulls first, as _sort_and_limit
        if not order_by or order_by == "id":
            order = f"id {direction}"
        else:
            order = f"nullif(doc -> %s::text, 'null'::jsonb) {direction}, id asc"
            params.append(order_by)
        sql = f"select doc from public.documents where {where} order by {order}"  # nosec B608 - fixed fragments; values are parameters
        if limit:
            sql += " limit %s"
            params.append(int(limit))
        return [Record(r[0]) for r in self._run(sql, params, fetch="all")]

    def find_at_most(self, collection, field, value):
        rows = self._run(
            """
            select doc from public.documents
            where collection = %s
              and jsonb_typeof(doc -> %s::text) = jsonb_typeof(%s)
              and doc -> %s::text <= %s
            order by id
            """,
            (collection, field, self._jsonb(value), field, self._jsonb(value)), fetch="all")
        return [Record(r[0]) for r in rows]

    def count(self, collection, **equals):
        where, params = self._where(collection, equals)
        row = self._run(f"select count(*) from public.documents where {where}", params, fetch="one")  # nosec B608 - fixed fragments; values are parameters
        return int(row[0])

    def _update(self, collection, doc_id, changes):
        changes = {k: v for k, v in changes.items() if k != "id"}
        row = self._run("update public.documents set doc = doc || %s where collection = %s and id = %s returning doc",
                        (self._jsonb(changes), collection, _as_int(doc_id)), fetch="one")
        return self._record(row)

    def _update_if(self, collection, doc_id, field, expected, changes):
        changes = {k: v for k, v in changes.items() if k != "id"}
        if expected is None:
            condition = "coalesce(doc -> %s::text, 'null'::jsonb) = 'null'::jsonb"
            cond_params: list[Any] = [field]
        else:
            condition = "doc -> %s::text = %s"
            cond_params = [field, self._jsonb(expected)]
        # One statement: a concurrent writer of the same row waits, then
        # re-checks the condition against the committed value and matches nothing
        count = self._run(
            f"update public.documents set doc = doc || %s where collection = %s and id = %s and {condition}",  # nosec B608 - fixed fragments; values are parameters
            [self._jsonb(changes), collection, _as_int(doc_id), *cond_params])
        return count == 1

    def delete(self, collection, doc_id):
        return self._run("delete from public.documents where collection = %s and id = %s",
                         (collection, _as_int(doc_id))) == 1

    def delete_where(self, collection, **equals):
        where, params = self._where(collection, equals)
        rows = self._run(f"delete from public.documents where {where} returning doc", params, fetch="all")  # nosec B608 - fixed fragments; values are parameters
        return sorted((Record(r[0]) for r in rows), key=lambda r: r.get("id") or 0)

    def ping(self) -> None:
        self._run("select 1 from public.documents limit 1", fetch="one")

    def clear(self) -> None:
        self._run("truncate public.documents, public.document_counters")


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_store(backend: str, *, local_path: str, database_url: str | None = None, pool_max: int = 5) -> Store:
    if backend == "memory":
        return MemoryStore()
    if backend == "local":
        return LocalStore(local_path)
    if backend == "postgres":
        return PostgresStore.from_settings(database_url, max_size=pool_max)
    if backend == "firestore":
        raise StoreUnavailableError(
            "Firestore is no longer supported: TestSphere now stores its data in Supabase (PostgreSQL). Set "
            "DATABASE_URL (DATABASE_BACKEND=postgres) to the Supabase Session pooler connection string.")
    raise StoreUnavailableError(f"Unknown DATABASE_BACKEND '{backend}' (use postgres, local or memory).")


def iter_ids(rows: Iterable[Record]) -> list[int]:
    return [r["id"] for r in rows]
