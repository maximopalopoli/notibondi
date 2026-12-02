import importlib.util
import sqlite3
from pathlib import Path

import pytest
from google.transit import gtfs_realtime_pb2

# pilot/ isn't a package: load the script by path.
_spec = importlib.util.spec_from_file_location(
    "tracker", Path(__file__).parents[1] / "pilot" / "tracker.py"
)
tracker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tracker)


def _feed() -> gtfs_realtime_pb2.FeedMessage:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = 1000
    v = feed.entity.add(id="1").vehicle
    v.vehicle.id = "bus1"
    v.timestamp = 990
    v.position.latitude, v.position.longitude = -34.6, -58.4
    return feed


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(tracker.SCHEMA)
    yield conn
    conn.close()


def _run(db, monkeypatch, results):
    """Poll once with fetch returning (or raising) each of results in turn."""
    calls = iter(results)

    def fake_fetch(creds):
        r = next(calls)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(tracker, "fetch", fake_fetch)
    tracker.poll(db, None, [None], {})
    return db.execute("SELECT ok, error FROM polls ORDER BY rowid").fetchall()


def test_ok_first_try(db, monkeypatch):
    assert _run(db, monkeypatch, [_feed()]) == [(1, None)]
    assert db.execute("SELECT count(*) FROM pos").fetchone() == (1,)


def test_retry_after_timeout_records_both(db, monkeypatch):
    polls = _run(db, monkeypatch, [TimeoutError("read timed out"), _feed()])
    assert polls == [(0, "TimeoutError: read timed out"), (1, None)]
    assert db.execute("SELECT count(*) FROM pos").fetchone() == (1,)


def test_gives_up_after_retries(db, monkeypatch):
    errors = [ConnectionResetError("reset")] * (tracker.RETRIES + 1)
    polls = _run(db, monkeypatch, errors)
    assert polls == [(0, "ConnectionResetError: reset")] * (tracker.RETRIES + 1)
    assert db.execute("SELECT count(*) FROM pos").fetchone() == (0,)
