import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from recall.auth import SupabaseAuth
from recall.storage import SupabaseStore
from server import create_app
from test_backend import example


class PostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import pgserver
            import psycopg
        except ImportError:
            raise unittest.SkipTest("Install pgserver and psycopg for isolated PostgreSQL tests")
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        pg = pgserver.get_server(Path(directory.name) / "pgdata")
        cls.addClassCleanup(pg.cleanup)
        migration = next(Path("supabase/migrations").glob("*_recall_lens.sql")).read_text()
        with psycopg.connect(pg.get_uri()) as db:
            db.execute("CREATE ROLE anon NOLOGIN")
            db.execute("CREATE ROLE authenticated NOLOGIN")
            db.execute(migration)
            db.execute(migration)
            db.execute("CREATE ROLE investigator NOLOGIN")
            db.execute("GRANT USAGE ON SCHEMA recall_lens TO investigator")
            db.execute("GRANT SELECT, INSERT, UPDATE ON recall_lens.cases TO investigator")
            db.execute("GRANT SELECT, INSERT ON recall_lens.events TO investigator")
            for role in ("anon", "authenticated"):
                allowed = db.execute("SELECT has_schema_privilege(%s, 'recall_lens', 'usage')", (role,)).fetchone()
                if allowed[0]:
                    raise AssertionError("Private schema accessible to API roles")
        cls.store = SupabaseStore(pg.get_uri())
        cls.addClassCleanup(cls.store.engine.dispose)
        cls.app = create_app(store=cls.store, auth=SupabaseAuth("https://example.supabase.co", "sb_publishable_test"))

    def setUp(self):
        self.owner = str(uuid4())
        self.user = patch("recall.auth.SupabaseAuth.owner", return_value=self.owner).start()
        self.addCleanup(patch.stopall)
        self.client = self.app.test_client()
        created = self.client.post("/api/cases", json=example())
        self.assertEqual(created.status_code, 201)
        self.url = "/api/cases/" + created.json["id"]

    def test_cross_account_isolation_and_event_replay(self):
        entry = {"record": "mixer", "revision": 0, "values": ["R2"]}
        saved = self.client.post(self.url + "/evidence", json=entry)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get(self.url).json, saved.json)
        self.user.return_value = str(uuid4())
        self.assertEqual(self.client.get("/api/cases").json["cases"], [])
        for path in ("", "/distribution.csv"):
            self.assertEqual(self.client.get(self.url + path).status_code, 404)
        self.assertEqual(self.client.post(self.url + "/undo", json={"revision": 1}).status_code, 404)
        self.user.return_value = self.owner
        result = self.client.post(self.url + "/undo", json={"revision": 1}).json
        self.assertEqual(result["revision"], 2)
        self.assertEqual(result["result"]["packets_in_scope"], 10000)
        self.assertEqual(self.client.get(self.url).json, result)

    def test_postgres_policy_isolates_nonprivileged_role(self):
        for owner, expected in [(self.owner, 1), (str(uuid4()), 0)]:
            with self.store.connect(owner) as db:
                db.exec_driver_sql("SET LOCAL ROLE investigator")
                self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM recall_lens.cases").scalar(), expected)

    def test_two_writers_cannot_commit_the_same_revision(self):
        def apply(run):
            entry = {"record": "mixer", "revision": 0, "values": [run]}
            return self.app.test_client().post(self.url + "/evidence", json=entry).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(apply, ["R1", "R2"]))
        self.assertEqual(sorted(outcomes), [200, 409])
        saved = self.client.get(self.url).json
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(len(saved["events"]), 1)
