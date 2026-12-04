"""
The Firebase -> Supabase move (scripts/migrate_firebase_to_supabase.py): uid
remapping, user matching, which documents move, and an end-to-end run into
PostgreSQL (TEST_POSTGRES_URL) that the app's own store then reads.
"""

import json
import os
from datetime import UTC, datetime

import httpx
import pytest

from app.supabase_admin import admin_client
from scripts import migrate_firebase_to_supabase as mig

OLD_A = "Fb0aliceUid00000000000000000"
OLD_B = "Fb0bobUid0000000000000000000"
NEW_A = "11111111-1111-4111-8111-111111111111"


class FakeAuthAdmin:
    """Supabase's /auth/v1/admin/users: existing users, and the ones created."""

    def __init__(self, existing=()):
        self.users = [dict(u) for u in existing]
        self.created = []

    def handle(self, request):
        if request.method == "GET":
            return httpx.Response(200, json={"users": self.users})
        body = json.loads(request.content)
        user = {"id": f"00000000-0000-4000-8000-{len(self.users):012d}", **body}
        self.users.append(user)
        self.created.append(body)
        return httpx.Response(200, json=user)

    def client(self):
        return admin_client(url="https://ref.supabase.co", secret_key="sb_secret_t",
                            transport=httpx.MockTransport(self.handle))


def test_remap_replaces_whole_uids_and_key_prefixes_only():
    uid_map = {OLD_A: NEW_A}
    doc = {"owner_uid": OLD_A, "note": f"made by {OLD_A}", "steps": [{"screenshot": f"{OLD_A}/executions/4/s/shot.png"}],
           "by_user": {OLD_A: 3}, "other": "someone-else/x", "n": 3, "flag": None}
    assert mig.remap(doc, uid_map) == {
        "owner_uid": NEW_A, "note": f"made by {OLD_A}",  # free text is left alone
        "steps": [{"screenshot": f"{NEW_A}/executions/4/s/shot.png"}],
        "by_user": {NEW_A: 3}, "other": "someone-else/x", "n": 3, "flag": None}


def test_users_are_matched_by_email_and_created_once():
    admin = FakeAuthAdmin(existing=[{"id": NEW_A, "email": "Alice@Example.com"}])
    report = mig.Report()
    users = [
        mig.FirebaseUser(OLD_A, "alice@example.com", providers=["google.com"]),
        mig.FirebaseUser(OLD_B, "bob@example.com", email_verified=False, display_name="Bob", providers=["password"]),
        mig.FirebaseUser("guest1", None),
        mig.FirebaseUser("phone1", None, providers=["phone"]),
    ]
    with admin.client() as client:
        uid_map = mig.map_users(users, client, report, dry_run=False)
    assert uid_map[OLD_A] == NEW_A  # reused, whatever the email's case
    assert set(uid_map) == {OLD_A, OLD_B}
    assert admin.created == [{"email": "bob@example.com", "email_confirm": False, "user_metadata": {"full_name": "Bob"},
                              "app_metadata": {"migrated_from": "firebase", "firebase_uid": OLD_B}}]
    assert (report.users_created, report.users_reused) == (1, 1)
    assert [u["uid"] for u in report.users_unmapped] == ["guest1", "phone1"]


def test_google_and_github_users_arrive_confirmed():
    admin = FakeAuthAdmin()
    with admin.client() as client:
        mig.map_users([mig.FirebaseUser(OLD_A, "a@example.com", providers=["github.com"])], client, mig.Report(),
                      dry_run=False)
    assert admin.created[0]["email_confirm"] is True


def test_a_dry_run_creates_nobody():
    admin = FakeAuthAdmin()
    report = mig.Report()
    with admin.client() as client:
        uid_map = mig.map_users([mig.FirebaseUser(OLD_A, "a@example.com")], client, report, dry_run=True)
    assert admin.created == [] and report.users_created == 1 and OLD_A in uid_map


def test_documents_of_users_without_an_account_stay_behind():
    written = []
    report = mig.Report()
    docs = [
        ("projects", 1, {"id": 1, "owner_uid": OLD_A, "name": "kept"}),
        ("projects", 2, {"id": 2, "owner_uid": "guest1", "name": "guest's"}),
        ("users", 1, {"id": 1, "uid": OLD_A}),
        ("users", 2, {"id": 2, "uid": "guest1"}),
        ("agent_memory", 7, {"selector": "#buy"}),       # no owner: shared, kept
        ("projects", 3, {"owner_uid": "local-dev"}),      # the no-sign-in user: kept as is
    ]
    mig.migrate_documents(docs, {OLD_A: NEW_A}, written.extend, report, batch_size=2)
    assert [(c, i) for c, i, _ in written] == [("projects", 1), ("users", 1), ("agent_memory", 7), ("projects", 3)]
    assert written[0][2]["owner_uid"] == NEW_A and written[1][2]["uid"] == NEW_A
    assert written[3][2]["id"] == 3  # the id is always in the document
    assert report.documents == {"projects": 2, "users": 1, "agent_memory": 1}
    assert report.documents_skipped == {"projects": 1, "users": 1}


def test_artifacts_move_under_the_new_id():
    class Target:
        def __init__(self):
            self.files = {}

        def put(self, key, data, content_type):
            self.files[key] = (data, content_type)

    target, report = Target(), mig.Report()
    objects = [(f"{OLD_A}/executions/4/s1/screenshot.png", lambda: (b"png", "image/png")),
               (f"{OLD_A}/baselines/9.png", lambda: (b"base", "image/png")),
               ("guest1/executions/5/trace.zip", lambda: (b"zip", "application/zip")),
               ("stray-file", lambda: (b"", "x"))]
    mig.migrate_artifacts(objects, {OLD_A: NEW_A}, target, report, dry_run=False)
    assert sorted(target.files) == [f"{NEW_A}/baselines/9.png", f"{NEW_A}/executions/4/s1/screenshot.png"]
    assert (report.artifacts_copied, report.artifacts_skipped) == (2, 2)


# ── End to end into PostgreSQL ────────────────────────────────


class FakeFirestore:
    """db.collections() -> collections with .id and .stream() of snapshots."""

    def __init__(self, data):
        self.data = data

    def collections(self):
        class Snap:
            def __init__(self, doc_id, doc):
                self.id, self._doc = doc_id, doc

            def to_dict(self):
                return dict(self._doc)

        class Coll:
            def __init__(self, name, docs):
                self.id, self._docs = name, docs

            def stream(self):
                return [Snap(k, v) for k, v in self._docs.items()]

        return [Coll(name, docs) for name, docs in self.data.items()]


@pytest.fixture
def pg():
    from app.database.store import PostgresStore

    url = os.getenv("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("No PostgreSQL to test against (set TEST_POSTGRES_URL)")
    store = PostgresStore(url, max_size=2)
    store.ensure_schema()
    store.clear()
    yield store
    store.clear()
    store.close()


def test_a_full_run_lands_in_postgres_and_the_app_reads_it(pg):
    firestore = FakeFirestore({
        "_meta": {"counters_projects": {"next": 41}},
        "projects": {"7": {"id": 7, "owner_uid": OLD_A, "name": "Shop",
                           "next_run_at": datetime(2026, 12, 1, tzinfo=UTC)},  # Firestore gives datetimes back
                     "41": {"id": 41, "owner_uid": OLD_A, "name": "Blog"}},
        "test_executions": {"3": {"id": 3, "owner_uid": OLD_A, "steps": [{"screenshot": f"{OLD_A}/executions/3/a.png"}]}},
        "users": {"1": {"id": 1, "uid": OLD_A, "email": "a@example.com"}},
    })
    report = mig.Report()
    uid_map = {OLD_A: NEW_A}
    for _ in range(2):  # a rerun replaces, never duplicates
        mig.migrate_documents(mig.firestore_documents(firestore), uid_map, mig.postgres_writer(pg), report)
        mig.advance_counters(pg)

    assert [p.name for p in pg.find("projects", owner_uid=NEW_A, order_by="id")] == ["Shop", "Blog"]
    assert pg.find("projects", owner_uid=OLD_A) == []
    assert pg.get("projects", 7).next_run_at == "2026-12-01T00:00:00+00:00"
    assert pg.get("test_executions", 3).steps[0]["screenshot"] == f"{NEW_A}/executions/3/a.png"
    assert pg.find_one("users", uid=NEW_A).email == "a@example.com"
    assert pg.count("projects") == 2
    assert pg.insert("projects", name="new", owner_uid=NEW_A).id == 42  # ids continue past the copied ones
    assert pg.insert("audit_events", message="first").id == 1
