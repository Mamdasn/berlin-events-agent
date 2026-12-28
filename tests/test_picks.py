import os
from contextlib import closing

import psycopg2
import pytest
from fastapi import HTTPException

from agent.db.repository import EventRepository, PickConflict
from agent.service import parse_editor_choice_items


def changes(*items):
    return parse_editor_choice_items({"items": list(items)})


def test_require_explicit_pick_changes():
    assert changes() == []
    with pytest.raises(HTTPException):
        changes({"event_id": 1, "note": "old client"})
    with pytest.raises(HTTPException):
        changes({"event_id": 1, "version": None, "remove": True})


def test_preserve_unseen_picks_and_reject_stale_changes():
    dsn = os.getenv("CURATOR_TEST_DSN")
    if not dsn:
        pytest.skip("Set CURATOR_TEST_DSN to run with disposable PostgreSQL")
    with closing(psycopg2.connect(dsn)) as conn:
        class TempDatabase:
            def execute(self, run):
                with conn, conn.cursor() as cur:
                    return run(cur)

        repo = EventRepository(TempDatabase())
        with conn, conn.cursor() as cur:
            cur.execute("""
                CREATE TEMP TABLE editors_choice (
                    event_id bigint PRIMARY KEY, note text, selected_by text,
                    selected_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            cur.execute("INSERT INTO editors_choice (event_id) SELECT generate_series(1,201)")
            cur.execute("CREATE TEMP VIEW visible_events AS SELECT generate_series(1,202) AS id")
            cur.execute("SELECT selected_at FROM editors_choice WHERE event_id = 1")
            version = cur.fetchone()[0].isoformat()
        edit = {"event_id": 1, "version": version, "note": "updated"}
        repo.apply_featured(changes(edit))
        with pytest.raises(PickConflict):
            repo.apply_featured(changes({"event_id": 203, "version": None}))
        with pytest.raises(PickConflict):
            repo.apply_featured(changes({"event_id": 202, "version": None}, dict(edit, remove=True)))
        repo.apply_featured(changes({"event_id": 2, "version": version, "remove": True}))
        with conn.cursor() as cur:
            cur.execute("SELECT event_id, note FROM editors_choice ORDER BY event_id")
            assert cur.fetchall() == [(1, "updated")] + [(i, None) for i in range(3, 202)]
