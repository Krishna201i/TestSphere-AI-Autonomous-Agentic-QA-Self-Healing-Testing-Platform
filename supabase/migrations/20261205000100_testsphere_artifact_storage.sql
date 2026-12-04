-- TestSphere-AI — artifact storage on Supabase Storage (app/artifacts.py: SupabaseArtifactStore).
--
-- A private bucket for run artifacts (screenshots, DOM snapshots, traces,
-- visual baselines), keyed "{owner_uid}/executions/{id}/..." and
-- "{owner_uid}/baselines/{test_case_id}.png".  No storage policies: only the
-- backend's secret key (service_role) reads or writes it; the dashboard gets
-- artifacts through the API, which checks ownership first.
--
-- The document store's tables are in backend/app/database/schema.sql (migration
-- "testsphere_document_store").

insert into storage.buckets (id, name, public, file_size_limit)
values ('testsphere-artifacts', 'testsphere-artifacts', false, 20971520)  -- 20 MiB, MAX_ARTIFACT_BYTES
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit;

-- Object names under a prefix, optionally only those last written before a
-- time: one indexed query instead of walking the Storage list API folder by
-- folder.  Used for deleting an execution's or an account's artifacts, and for
-- ARTIFACT_RETENTION_DAYS (re-saved baselines get a new updated_at, so a
-- baseline still in use never expires).
create or replace function public.testsphere_artifact_names(
    p_bucket text,
    p_prefix text,
    p_older_than timestamptz default null
) returns setof text
language sql
stable
security invoker
set search_path = ''
as $$
    select o.name
    from storage.objects o
    where o.bucket_id = p_bucket
      and starts_with(o.name, p_prefix)
      and (p_older_than is null or coalesce(o.updated_at, o.created_at) < p_older_than)
    order by o.name
$$;

revoke execute on function public.testsphere_artifact_names(text, text, timestamptz) from public, anon, authenticated;
grant execute on function public.testsphere_artifact_names(text, text, timestamptz) to service_role;
