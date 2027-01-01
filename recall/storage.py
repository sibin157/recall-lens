import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from .models import Case
from .solver import Conflict


class LocalStore:
    """Read existing single-device investigations without changing their schema."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY, definition TEXT NOT NULL, events TEXT NOT NULL,
                revision INTEGER NOT NULL, created_at TEXT NOT NULL
            )""")
            if "owner" not in {col[1] for col in db.execute("PRAGMA table_info(cases)")}:
                db.execute("ALTER TABLE cases ADD COLUMN owner TEXT")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            yield db

    def create(self, owner, case_id, case):
        with self.connect() as db:
            db.execute("INSERT INTO cases (id, definition, events, revision, created_at, owner) "
                       "VALUES (?, ?, '[]', 0, ?, ?)",
                       (case_id, case.model_dump_json(), datetime.now(timezone.utc).isoformat(), owner))

    def list_cases(self, owner):
        with self.connect() as db:
            rows = db.execute("SELECT id, definition, revision, created_at FROM cases "
                              "WHERE owner IS ? ORDER BY created_at DESC", (owner,))
            return [(row[0], Case.model_validate_json(row[1]), row[2], row[3]) for row in rows]

    def load(self, owner, case_id):
        with self.connect() as db:
            row = db.execute("SELECT definition, events FROM cases WHERE id = ? AND owner IS ?",
                             (case_id, owner)).fetchone()
        if row:
            return Case.model_validate_json(row[0]), json.loads(row[1])

    def append(self, owner, case_id, events):
        with self.connect() as db:
            updated = db.execute(
                "UPDATE cases SET events = ?, revision = ? WHERE id = ? AND revision = ? AND owner IS ?",
                (json.dumps(events), len(events), case_id, len(events) - 1, owner),
            )
            if updated.rowcount != 1:
                raise Conflict("This case changed. Reload it before submitting evidence.")


class SupabaseStore:
    def __init__(self, connection):
        url = make_url(connection)
        if url.get_backend_name() not in {"postgres", "postgresql"}:
            raise ValueError("Expected a PostgreSQL connection URL")
        self.engine = create_engine(
            url.set(drivername="postgresql+psycopg"),
            pool_size=4, max_overflow=2, pool_pre_ping=True, pool_recycle=300,
            connect_args={"prepare_threshold": None, "connect_timeout": 8},
        )

    @contextmanager
    def connect(self, owner):
        with self.engine.begin() as db:
            db.execute(text("SELECT set_config('recall_lens.owner_id', :owner, true)"), {"owner": owner})
            yield db

    def create(self, owner, case_id, case):
        with self.connect(owner) as db:
            db.execute(text("""
                INSERT INTO recall_lens.cases (id, owner_id, definition)
                VALUES (:id, :owner, CAST(:definition AS jsonb))
            """), {"id": case_id, "owner": owner, "definition": case.model_dump_json()})

    def list_cases(self, owner):
        with self.connect(owner) as db:
            rows = db.execute(text("""
                SELECT id, definition, revision, created_at FROM recall_lens.cases
                WHERE owner_id = :owner ORDER BY created_at DESC
            """), {"owner": owner})
            return [(row.id, Case.model_validate(row.definition), row.revision, row.created_at.isoformat())
                    for row in rows]

    def load(self, owner, case_id):
        with self.connect(owner) as db:
            # A single statement keeps the definition and event stream on the same snapshot.
            row = db.execute(text("""
                SELECT c.definition, c.revision,
                       COALESCE(jsonb_agg(e.event ORDER BY e.revision)
                                FILTER (WHERE e.revision IS NOT NULL), '[]'::jsonb) AS events
                FROM recall_lens.cases c LEFT JOIN recall_lens.events e ON e.case_id = c.id
                WHERE c.id = :id AND c.owner_id = :owner GROUP BY c.id
            """), {"id": case_id, "owner": owner}).one_or_none()
        if row:
            if len(row.events) != row.revision:
                raise RuntimeError("The investigation event stream is incomplete")
            return Case.model_validate(row.definition), row.events

    def append(self, owner, case_id, events):
        with self.connect(owner) as db:
            params = {"id": case_id, "owner": owner, "previous": len(events) - 1}
            revision = db.execute(text("""
                UPDATE recall_lens.cases SET revision = revision + 1
                WHERE id = :id AND owner_id = :owner AND revision = :previous
                RETURNING revision
            """), params).scalar_one_or_none()
            if revision is None:
                raise Conflict("This case changed. Reload it before submitting evidence.")
            db.execute(text("""
                INSERT INTO recall_lens.events (case_id, revision, event)
                VALUES (:id, :revision, CAST(:event AS jsonb))
            """), {"id": case_id, "revision": revision, "event": json.dumps(events[-1])})
