-- TestSphere-AI — PostgreSQL schema for the document store (app/database/store.py: PostgresStore).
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
