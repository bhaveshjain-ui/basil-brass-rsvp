"""Test setup.

By default every test gets its own empty SQLite file. To run the SAME suite against PostgreSQL (an embedded
Postgres server, one isolated schema per test), set BASIL_BRASS_TEST_BACKEND=postgres:

    $env:BASIL_BRASS_TEST_BACKEND = "postgres"; python -m pytest -q
"""
import os
import uuid

import pytest

from basil_brass import clock

BACKEND = os.environ.get("BASIL_BRASS_TEST_BACKEND", "sqlite").strip().lower()

# Tests that exercise SQLite-only behaviour (upgrading old SQLite files, sqlite_master): skipped on Postgres.
SQLITE_ONLY = ("upgraded_in_place", "old_database", "old_stage3", "schema_has_all_four")


def pytest_collection_modifyitems(config, items):
    if BACKEND != "postgres":
        return
    skip = pytest.mark.skip(reason="SQLite-only test")
    for item in items:
        if any(marker in item.name for marker in SQLITE_ONLY):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def pg_server(tmp_path_factory):
    """One embedded PostgreSQL server for the whole test session (skipped if pgserver is not installed)."""
    try:
        import pgserver
    except ImportError:
        pytest.skip("pgserver is not installed")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    yield server.get_uri()
    server.cleanup()


@pytest.fixture
def pg_schema(pg_server):
    """A fresh, empty schema in the embedded server; dropped afterwards."""
    import psycopg
    name = "t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(pg_server, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{name}"')
    yield pg_server, name
    with psycopg.connect(pg_server, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA "{name}" CASCADE')


@pytest.fixture(autouse=True)
def temp_db(request, tmp_path, monkeypatch):
    """Every test gets its own empty database; the real data/ file is never touched."""
    # Always start from the safe default: simulated email, no credentials, no deployment settings.
    for name in list(os.environ):
        if name.startswith("BASIL_BRASS_") or name in ("DATABASE_URL", "POSTGRES_URL", "VERCEL", "CRON_SECRET"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER", "off")   # tests drive the scheduler by hand
    path = tmp_path / "test.db"
    if BACKEND == "postgres":
        url, schema = request.getfixturevalue("pg_schema")
        monkeypatch.setenv("BASIL_BRASS_DATABASE_URL", url)
        monkeypatch.setenv("BASIL_BRASS_PG_SCHEMA", schema)
    else:
        monkeypatch.setenv("BASIL_BRASS_DB", str(path))
    clock.reset()
    yield path
    clock.reset()
