import logging
import time

import pytest
from fastapi.testclient import TestClient

import notibondi.main
from notibondi.db import get_conn, get_engine
from notibondi.main import app, get_live
from notibondi.worker import MAX_FEED_AGE_SECONDS, LiveFeed, feed_health


def fetched_ago(seconds: float) -> LiveFeed:
    return LiveFeed(fetched_at=time.monotonic() - seconds)


@pytest.fixture
def client_with_live(app_engine):
    """A TestClient whose /health sees the LiveFeed the test gives it, and
    the test database (up, unless a test swaps get_engine)."""

    def make(live: LiveFeed) -> TestClient:
        app.dependency_overrides[get_live] = lambda: live
        app.dependency_overrides.setdefault(get_engine, lambda: app_engine)
        return TestClient(app)

    yield make
    app.dependency_overrides.clear()


# feed_health


def test_a_fresh_feed_is_ok():
    health = feed_health(fetched_ago(42.4))

    assert health.status == "ok"
    assert health.feed_age_seconds == 42


def test_an_old_feed_is_degraded():
    health = feed_health(fetched_ago(MAX_FEED_AGE_SECONDS + 1))

    assert health.status == "degraded"
    assert health.feed_age_seconds == MAX_FEED_AGE_SECONDS + 1


def test_a_feed_right_at_the_limit_is_still_ok():
    # A few ms pass between fetched_ago() and feed_health(), so aim just below.
    health = feed_health(fetched_ago(MAX_FEED_AGE_SECONDS - 0.5))

    assert health.status == "ok"


def test_no_feed_yet_is_degraded_with_no_age():
    health = feed_health(LiveFeed())

    assert health.status == "degraded"
    assert health.feed_age_seconds is None


def test_the_age_is_a_whole_number_of_seconds():
    assert isinstance(feed_health(fetched_ago(12.9)).feed_age_seconds, int)


# GET /health


def test_health_endpoint_reports_a_fresh_feed(client_with_live):
    response = client_with_live(fetched_ago(10)).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "ok",
        "feed_age_seconds": 10,
        "vehicles_age_seconds": None,
        "version": "dev",
    }


def test_health_endpoint_stays_200_when_degraded(client_with_live):
    # Degraded means "no live data", not "the app is down": still 200.
    response = client_with_live(LiveFeed()).get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "degraded",
        "database": "ok",
        "feed_age_seconds": None,
        "vehicles_age_seconds": None,
        "version": "dev",
    }


def test_health_reports_the_commit_the_image_was_built_from(
    client_with_live, monkeypatch
):
    # In an image, GIT_SHA comes from the Dockerfile ARG (make image)
    settings = notibondi.main.get_settings().model_copy(update={"git_sha": "2150008"})
    monkeypatch.setattr(notibondi.main, "get_settings", lambda: settings)

    response = client_with_live(fetched_ago(10)).get("/health")

    assert response.json()["version"] == "2150008"


def test_health_is_registered_once():
    paths = [route.path for route in app.routes if route.path == "/health"]
    assert paths == ["/health"]


def test_the_positions_age_is_reported():
    live = LiveFeed(fetched_at=time.monotonic(), vehicles_at=time.monotonic() - 30.6)

    assert feed_health(live).vehicles_age_seconds == 30


def test_no_positions_yet_has_no_age():
    assert feed_health(fetched_ago(10)).vehicles_age_seconds is None


def test_old_positions_do_not_make_the_app_degraded():
    # The map gets worse, but the arrivals still work
    live = LiveFeed(
        fetched_at=time.monotonic(),
        vehicles_at=time.monotonic() - MAX_FEED_AGE_SECONDS * 10,
    )

    assert feed_health(live).status == "ok"


# Without the database


def test_health_is_503_and_down_without_the_database(client_with_live, dead_engine):
    app.dependency_overrides[get_engine] = lambda: dead_engine

    response = client_with_live(fetched_ago(10)).get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "down"
    assert response.json()["database"] == "down"
    # The feed is still reported: it says what else is (or isn't) working
    assert response.json()["feed_age_seconds"] == 10


@pytest.mark.anyio
async def test_the_database_check_gives_up_on_a_database_that_hangs(monkeypatch):
    def hangs(engine):
        time.sleep(0.5)
        return True

    monkeypatch.setattr(notibondi.main, "HEALTH_DB_TIMEOUT_S", 0.05)
    monkeypatch.setattr(notibondi.main, "database_ok", hangs)

    started = time.monotonic()
    status = await notibondi.main.database_status(None)

    assert status == "down"
    # Answered at the timeout, without waiting for the stuck thread
    assert time.monotonic() - started < 0.4


@pytest.fixture
def client_without_db(dead_engine):
    def dead_conn():
        with dead_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = dead_conn
    app.dependency_overrides[get_live] = LiveFeed
    yield TestClient(app)
    app.dependency_overrides.clear()


NEARBY = "/api/v1/stops/nearby?lat=-34.6037&lon=-58.3816"


def test_a_route_without_the_database_is_503_not_500(client_without_db):
    response = client_without_db.get(NEARBY)

    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable"}
    assert response.headers["retry-after"] == "10"


def test_a_database_error_logs_one_line(client_without_db, caplog):
    caplog.set_level(logging.WARNING, logger="notibondi.main")

    client_without_db.get(NEARBY)

    [record] = caplog.records
    message = record.getMessage()
    assert message.startswith("database unavailable: GET /api/v1/stops/nearby: ")
    assert "refused" in message
    assert "\n" not in message
    assert record.exc_info is None
    # The path, not the query: the location stays out of the log
    assert "34.6037" not in message


def test_startup_without_the_database_fails_with_one_clear_line(
    dead_engine, monkeypatch, caplog
):
    monkeypatch.setattr(notibondi.main, "get_engine", lambda: dead_engine)

    with (
        pytest.raises(RuntimeError, match="database unreachable") as exc,
        TestClient(app),
    ):
        pass

    assert "can't read the stops from the database:" in caplog.text
    assert "refused" in caplog.text
    # from None: no chain of driver exceptions behind it
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__
