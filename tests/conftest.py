import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import make_url

from notibondi.config import get_settings
from notibondi.db import APP_ROLE, get_conn, get_engine, make_engine
from notibondi.importer import import_gtfs
from notibondi.main import app, get_live
from notibondi.worker import LiveFeed

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "gtfs-mini"
PLANNER_DIR = Path(__file__).parent / "fixtures" / "gtfs-planner"


@pytest.fixture(scope="session")
def db_engine():
    # The owner: the tests create the schema, and app_engine drops to the app role
    settings = get_settings()
    url = make_url(settings.admin_database_url or settings.database_url)
    test_url = url.set(database="notibondi_test")
    test_url_str = test_url.render_as_string(hide_password=False)

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", test_url_str)
    command.upgrade(alembic_cfg, "head")

    # Same limit as the app, so a test that's too slow for it fails here
    engine = make_engine(test_url)
    yield engine

    engine.dispose()
    command.downgrade(alembic_cfg, "base")


@pytest.fixture(scope="session")
def app_engine(db_engine):
    """The test database as the app sees it: with notibondi_app's rights.
    The routes run on this one, so a route that needs a GRANT fails here."""
    engine = make_engine(db_engine.url, role=APP_ROLE)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def dead_engine():
    """Postgres as if it were stopped: nothing listens on port 1, so every
    connection is refused at once."""
    engine = make_engine("postgresql+psycopg://nobody:nothing@127.0.0.1:1/none")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def gtfs_loaded(db_engine, gtfs_zip):
    with db_engine.begin() as conn:
        import_gtfs(conn, gtfs_zip)


@pytest.fixture(scope="session")
def gtfs_zip(tmp_path_factory):
    base = tmp_path_factory.mktemp("gtfs") / "gtfs-mini"
    return shutil.make_archive(str(base), "zip", FIXTURE_DIR)


@pytest.fixture
def conn(db_engine, gtfs_loaded):
    with db_engine.connect() as conn:
        yield conn


@pytest.fixture
def planner_conn(db_engine, gtfs_loaded, tmp_path):
    """The planner's GTFS (test_planner.py says what's in it) loaded in a
    transaction, rolled back after: the other tests keep the mini GTFS."""
    zip_path = shutil.make_archive(str(tmp_path / "gtfs-planner"), "zip", PLANNER_DIR)
    with db_engine.connect() as conn:
        import_gtfs(conn, zip_path)
        yield conn
        conn.rollback()


@pytest.fixture
def client(app_engine, gtfs_loaded):
    def override():
        with app_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    app.dependency_overrides[get_engine] = lambda: app_engine
    # The lifespan (and so the worker) doesn't run in tests. An empty LiveFeed
    # is degraded, so routes fall back to the schedule unless a test says so.
    # A lambda, not the class: FastAPI would read its fields as query params
    app.dependency_overrides[get_live] = lambda: LiveFeed()
    yield TestClient(app)
    app.dependency_overrides.clear()
