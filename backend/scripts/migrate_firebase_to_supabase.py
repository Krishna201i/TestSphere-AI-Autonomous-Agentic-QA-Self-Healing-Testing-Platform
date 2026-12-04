"""
Move TestSphere's data from Firebase (Auth + Firestore, artifacts on S3 or
Cloud Storage) to Supabase (Auth + PostgreSQL + Storage).

    pip install -r scripts/requirements-migrate.txt         # firebase-admin (+ boto3 for S3 artifacts)
    export DATABASE_URL=...  SUPABASE_URL=...  SUPABASE_SECRET_KEY=...
    python -m scripts.migrate_firebase_to_supabase --firebase-key path/to/service-account.json --dry-run
    python -m scripts.migrate_firebase_to_supabase --firebase-key path/to/service-account.json \\
        [--artifacts-from-s3 BUCKET | --artifacts-from-gcs BUCKET]

Run from backend/.  What it does, in order:

1. Users.  Every Firebase Authentication user with an email address gets a
   Supabase Auth user with the same email (an existing one is reused, so a
   second run creates nobody twice).  Passwords cannot move (Firebase hashes
   them with its own scrypt variant): password users choose a new one with
   "Forgot password?".  Google and GitHub users just sign in again; Supabase
   attaches the provider to the account with the same verified email.
   Users without an email (guests, phone-only) cannot be matched and their
   data is left behind; the report lists them.
2. Documents.  Every Firestore collection is copied into public.documents
   with the same ids, so links and references between documents keep working.
   Each Firebase uid anywhere in a document (owner_uid, users.uid, artifact
   keys "<uid>/executions/...") becomes the new Supabase user id.  Existing
   rows with the same id are replaced, so a rerun refreshes rather than
   duplicates.  Id counters are moved past the largest id copied.
3. Artifacts (optional).  Screenshots, DOM snapshots, traces and visual
   baselines are copied from the S3 or Cloud Storage bucket into the private
   Supabase bucket, under the new user id.

--dry-run reads everything and reports what would happen without writing to
Supabase.  The uid map (old uid -> new id and email) is written to
--map-file; it holds email addresses: keep it out of the repository.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("testsphere.migrate")

LOCAL_UID = "local-dev"  # the single user of a server without sign-in: kept as is
VERIFIED_PROVIDERS = {"google.com", "github.com", "microsoft.com"}


@dataclass
class FirebaseUser:
    uid: str
    email: str | None
    email_verified: bool = False
    display_name: str | None = None
    photo_url: str | None = None
    providers: list[str] = field(default_factory=list)


@dataclass
class Report:
    users_created: int = 0
    users_reused: int = 0
    users_unmapped: list[dict[str, str]] = field(default_factory=list)
    documents: Counter = field(default_factory=Counter)
    documents_skipped: Counter = field(default_factory=Counter)
    artifacts_copied: int = 0
    artifacts_skipped: int = 0

    def lines(self) -> list[str]:
        out = [f"Users: {self.users_created} created, {self.users_reused} already in Supabase, "
               f"{len(self.users_unmapped)} without an email (not migrated)"]
        for u in self.users_unmapped:
            out.append(f"  - {u['uid']}: {u['reason']}")
        out.append(f"Documents: {sum(self.documents.values())} copied")
        out.extend(f"  - {name}: {n}" for name, n in sorted(self.documents.items()))
        if self.documents_skipped:
            out.append(f"Documents left behind (their owner has no Supabase account): "
                       f"{sum(self.documents_skipped.values())}")
            out.extend(f"  - {name}: {n}" for name, n in sorted(self.documents_skipped.items()))
        if self.artifacts_copied or self.artifacts_skipped:
            out.append(f"Artifacts: {self.artifacts_copied} copied, {self.artifacts_skipped} left behind")
        return out


# ── Uid remapping ─────────────────────────────────────────────


def remap(value: Any, uid_map: dict[str, str]) -> Any:
    """*value* with every old uid replaced: whole strings, and key prefixes "<uid>/..." (artifact keys)."""
    if isinstance(value, str):
        if value in uid_map:
            return uid_map[value]
        head, sep, rest = value.partition("/")
        if sep and head in uid_map:
            return f"{uid_map[head]}/{rest}"
        return value
    if isinstance(value, dict):
        return {remap(k, uid_map) if isinstance(k, str) else k: remap(v, uid_map) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [remap(v, uid_map) for v in value]
    return value


def owner_of(collection: str, doc: dict[str, Any]) -> str | None:
    owner = doc.get("owner_uid")
    if owner is None and collection == "users":
        owner = doc.get("uid")
    return owner if isinstance(owner, str) else None


# ── Users ─────────────────────────────────────────────────────


def firebase_users(app: Any) -> Iterator[FirebaseUser]:
    from firebase_admin import auth

    for u in auth.list_users(app=app).iterate_all():
        yield FirebaseUser(uid=u.uid, email=(u.email or None), email_verified=bool(u.email_verified),
                           display_name=u.display_name, photo_url=u.photo_url,
                           providers=[p.provider_id for p in (u.provider_data or [])])


def map_users(users: Iterable[FirebaseUser], client: Any, report: Report, *, dry_run: bool) -> dict[str, str]:
    """Old Firebase uid -> Supabase user id, creating the Supabase users that are missing."""
    from app.supabase_admin import create_auth_user, list_auth_users

    existing = {(u.get("email") or "").lower(): u["id"] for u in list_auth_users(client) if u.get("email")}
    uid_map: dict[str, str] = {}
    for user in users:
        if not user.email:
            reason = "guest (anonymous) account" if not user.providers else f"no email ({', '.join(user.providers)})"
            report.users_unmapped.append({"uid": user.uid, "reason": reason})
            continue
        email = user.email.lower()
        if email in existing:
            uid_map[user.uid] = existing[email]
            report.users_reused += 1
            continue
        if dry_run:
            uid_map[user.uid] = f"(new user for {email})"
            report.users_created += 1
            continue
        metadata = {k: v for k, v in {"full_name": user.display_name, "avatar_url": user.photo_url}.items() if v}
        created = create_auth_user(
            client, email=user.email,
            # Verified by Firebase or by Google/GitHub: they can sign in at once.  Otherwise the
            # first password reset confirms the address.
            email_confirm=bool(user.email_verified or VERIFIED_PROVIDERS.intersection(user.providers)),
            user_metadata=metadata, app_metadata={"migrated_from": "firebase", "firebase_uid": user.uid})
        uid_map[user.uid] = created["id"]
        existing[email] = created["id"]
        report.users_created += 1
    return uid_map


# ── Documents ─────────────────────────────────────────────────


def firestore_documents(db: Any) -> Iterator[tuple[str, int, dict[str, Any]]]:
    """(collection, id, document) for every TestSphere document (the _meta counters excluded)."""
    for coll in db.collections():
        if coll.id == "_meta":
            continue
        for snap in coll.stream():
            doc = snap.to_dict() or {}
            try:
                doc_id = int(doc.get("id", snap.id))
            except (TypeError, ValueError):
                logger.warning("Skipping %s/%s: not an integer id", coll.id, snap.id)
                continue
            yield coll.id, doc_id, doc


def migrate_documents(documents: Iterable[tuple[str, int, dict[str, Any]]], uid_map: dict[str, str],
                      write: Callable[[list[tuple[str, int, dict[str, Any]]]], None], report: Report,
                      *, batch_size: int = 500) -> None:
    batch: list[tuple[str, int, dict[str, Any]]] = []
    for collection, doc_id, doc in documents:
        owner = owner_of(collection, doc)
        if owner is not None and owner != LOCAL_UID and owner not in uid_map:
            report.documents_skipped[collection] += 1
            continue
        batch.append((collection, doc_id, {**remap(doc, uid_map), "id": doc_id}))
        report.documents[collection] += 1
        if len(batch) >= batch_size:
            write(batch)
            batch = []
    if batch:
        write(batch)


def postgres_writer(store: Any) -> Callable[[list[tuple[str, int, dict[str, Any]]]], None]:
    """Upsert batches into public.documents (a rerun replaces rather than duplicates)."""
    from psycopg.types.json import Jsonb

    from app.database.store import _dumps

    def write(batch: list[tuple[str, int, dict[str, Any]]]) -> None:
        with store._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                "insert into public.documents (collection, id, doc) values (%s, %s, %s) "
                "on conflict (collection, id) do update set doc = excluded.doc",
                [(c, i, Jsonb(d, dumps=_dumps)) for c, i, d in batch])
    return write


def advance_counters(store: Any) -> None:
    """Each collection's next id comes after the largest one copied."""
    store._run("""
        insert into public.document_counters (collection, last_id)
        select collection, max(id) from public.documents group by collection
        on conflict (collection) do update set last_id = greatest(public.document_counters.last_id, excluded.last_id)
    """)


# ── Artifacts ─────────────────────────────────────────────────

SOURCE_ROOT = "testsphere-artifacts/"  # where the S3 and Cloud Storage stores kept everything


def s3_objects(bucket: str) -> Iterator[tuple[str, Callable[[], tuple[bytes, str]]]]:
    import boto3

    client = boto3.client("s3")
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=SOURCE_ROOT):
        for item in page.get("Contents", []):
            key = item["Key"]

            def load(key: str = key) -> tuple[bytes, str]:
                obj = client.get_object(Bucket=bucket, Key=key)
                return obj["Body"].read(), obj.get("ContentType") or "application/octet-stream"
            yield key[len(SOURCE_ROOT):], load


def gcs_objects(app: Any, bucket: str) -> Iterator[tuple[str, Callable[[], tuple[bytes, str]]]]:
    from firebase_admin import storage

    for blob in storage.bucket(bucket, app=app).list_blobs(prefix=SOURCE_ROOT):
        def load(blob: Any = blob) -> tuple[bytes, str]:
            return blob.download_as_bytes(), blob.content_type or "application/octet-stream"
        yield blob.name[len(SOURCE_ROOT):], load


def migrate_artifacts(objects: Iterable[tuple[str, Callable[[], tuple[bytes, str]]]], uid_map: dict[str, str],
                      target: Any, report: Report, *, dry_run: bool) -> None:
    """Copy "<old uid>/..." objects to "<new id>/..." in the Supabase bucket."""
    from app.artifacts import safe_part

    by_part = {safe_part(old): new for old, new in uid_map.items()}
    by_part[LOCAL_UID] = LOCAL_UID
    for key, load in objects:
        owner, sep, rest = key.partition("/")
        if not sep or owner not in by_part:
            report.artifacts_skipped += 1
            continue
        if not dry_run:
            data, content_type = load()
            target.put(f"{safe_part(by_part[owner])}/{rest}", data, content_type)
        report.artifacts_copied += 1


# ── Command line ──────────────────────────────────────────────


def _firebase_app(key_path: str) -> Any:
    try:
        import firebase_admin
        from firebase_admin import credentials
    except ImportError:
        sys.exit("firebase-admin is needed to read Firebase: pip install -r scripts/requirements-migrate.txt")
    return firebase_admin.initialize_app(credentials.Certificate(key_path), name="migration")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--firebase-key", required=True, help="the Firebase service-account JSON file")
    parser.add_argument("--dry-run", action="store_true", help="read and report; write nothing to Supabase")
    parser.add_argument("--artifacts-from-s3", metavar="BUCKET", help="also copy artifacts from this S3 bucket")
    parser.add_argument("--artifacts-from-gcs", metavar="BUCKET", help="also copy artifacts from this Cloud Storage bucket")
    parser.add_argument("--map-file", default="firebase-uid-map.json",
                        help="where to write the uid map (holds emails: keep it private)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    for name in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SECRET_KEY"):
        if not os.getenv(name):
            sys.exit(f"{name} is not set (see .env.example).")

    app = _firebase_app(args.firebase_key)
    from firebase_admin import firestore

    from app.artifacts import SupabaseArtifactStore
    from app.config import settings
    from app.database.store import PostgresStore
    from app.supabase_admin import admin_client

    report = Report()
    client = admin_client()
    store = PostgresStore(settings.DATABASE_URL, max_size=2)
    try:
        if not args.dry_run:
            store.ensure_schema()

        logger.info("Reading Firebase Authentication users…")
        uid_map = map_users(firebase_users(app), client, report, dry_run=args.dry_run)

        logger.info("Copying Firestore documents…")
        write = (lambda batch: None) if args.dry_run else postgres_writer(store)
        migrate_documents(firestore_documents(firestore.client(app)), uid_map, write, report)
        if not args.dry_run:
            advance_counters(store)

        if args.artifacts_from_s3 or args.artifacts_from_gcs:
            logger.info("Copying artifacts…")
            objects = (s3_objects(args.artifacts_from_s3) if args.artifacts_from_s3
                       else gcs_objects(app, args.artifacts_from_gcs))
            target = SupabaseArtifactStore(settings.ARTIFACT_BUCKET, client=client)
            migrate_artifacts(objects, uid_map, target, report, dry_run=args.dry_run)
    finally:
        store.close()
        client.close()

    if not args.dry_run:
        Path(args.map_file).write_text(json.dumps(uid_map, indent=2), encoding="utf-8")
        logger.info("Uid map written to %s (it holds email addresses: keep it private)", args.map_file)
    print(("DRY RUN: nothing was written.\n" if args.dry_run else "") + "\n".join(report.lines()))
    if os.getenv("SECURITY_ACTIVE_SCAN_USERS"):
        print("SECURITY_ACTIVE_SCAN_USERS lists Firebase uids: replace them with the new ids from the uid map.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
