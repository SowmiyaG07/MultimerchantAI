"""
Database timeouts (app/database/database.py):
- DB_LOGIN_TIMEOUT_SECONDS: pyodbc.connect(timeout=...)
- DB_QUERY_TIMEOUT_SECONDS: pyodbc connection.timeout
- DB_LOCK_TIMEOUT_MS:       SET LOCK_TIMEOUT on every new connection

The first tests need no database. The tests marked "real DB" use the
configured SQL Server read-only (only tempdb is touched, by the lock
test) and are skipped when it cannot be reached.
"""
from dotenv import load_dotenv

load_dotenv()

import time  # noqa: E402

import pyodbc  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import event, text  # noqa: E402

import app.database.database as database  # noqa: E402
from app.database.database import engine  # noqa: E402


# ---------------------------------------------------------------
# Settings (no database needed)
# ---------------------------------------------------------------

def test_defaults():
    # The project .env does not set them, so the defaults apply.
    assert database.DB_LOGIN_TIMEOUT_SECONDS == 10
    assert database.DB_QUERY_TIMEOUT_SECONDS == 30
    assert database.DB_LOCK_TIMEOUT_MS == 5000


def test_value_from_env(monkeypatch):
    monkeypatch.setenv("DB_TEST_TIMEOUT", " 25 ")
    assert database._positive_int("DB_TEST_TIMEOUT", 10) == 25


def test_default_when_unset(monkeypatch):
    monkeypatch.delenv("DB_TEST_TIMEOUT", raising=False)
    assert database._positive_int("DB_TEST_TIMEOUT", 10) == 10


@pytest.mark.parametrize("bad", ["abc", "", "1.5", "0", "-5"])
def test_invalid_value_stops_startup(monkeypatch, bad):
    monkeypatch.setenv("DB_TEST_TIMEOUT", bad)
    with pytest.raises(ValueError, match="DB_TEST_TIMEOUT"):
        database._positive_int("DB_TEST_TIMEOUT", 10)


def test_pool_settings_are_unchanged():
    pool = engine.pool
    assert pool.size() == 5
    assert pool._max_overflow == 10
    assert pool._timeout == 30
    assert pool._recycle == 1800
    assert pool._pre_ping is True
    assert engine.hide_parameters is True


class Stop(Exception):
    pass


def test_login_timeout_is_passed_to_pyodbc_connect(monkeypatch):
    seen = {}

    def fake_connect(*args, **kwargs):
        seen.update(kwargs)
        raise Stop()            # stop before a real connection is made

    engine.dispose()            # so the pool must open a new connection
    monkeypatch.setattr(engine.dialect, "connect", fake_connect)
    try:
        with pytest.raises(Stop):
            engine.raw_connection()
    finally:
        engine.dispose()

    assert seen["timeout"] == 10


class FakeCursor:
    def __init__(self):
        self.sql = []
        self.closed = False

    def execute(self, sql):
        self.sql.append(sql)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.timeout = 0
        self.cursors = []

    def cursor(self):
        cursor = FakeCursor()
        self.cursors.append(cursor)
        return cursor


def test_connect_listener_sets_query_and_lock_timeout():
    connection = FakeConnection()
    database.set_connection_timeouts(connection, None)

    assert connection.timeout == 30
    assert connection.cursors[0].sql == ["SET LOCK_TIMEOUT 5000"]
    assert connection.cursors[0].closed


def test_connect_listener_is_registered_on_the_engine():
    assert event.contains(engine, "connect", database.set_connection_timeouts)


# ---------------------------------------------------------------
# Real DB (read-only; skipped when SQL Server is unreachable)
# ---------------------------------------------------------------

@pytest.fixture(scope="module")
def real_db():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as error:
        pytest.skip(f"SQL Server not reachable: {type(error).__name__}")
    yield
    engine.dispose()


def lock_timeout(connection):
    return connection.execute(text("SELECT @@LOCK_TIMEOUT")).scalar()


def test_new_connection_has_both_timeouts(real_db):
    engine.dispose()
    with engine.connect() as connection:
        assert lock_timeout(connection) == 5000
        assert connection.connection.dbapi_connection.timeout == 30


def test_reused_pool_connection_keeps_both_timeouts(real_db):
    engine.dispose()
    with engine.connect() as connection:
        first = connection.connection.dbapi_connection
        lock_timeout(connection)
        connection.rollback()

    # Checked back in (rolled back) and out again: same pyodbc connection.
    with engine.connect() as connection:
        assert connection.connection.dbapi_connection is first
        assert lock_timeout(connection) == 5000
        assert connection.connection.dbapi_connection.timeout == 30


def test_app_sessions_get_the_timeouts(real_db):
    """get_connection() is what every tool and service uses."""
    generator = database.get_connection()
    db = next(generator)
    try:
        assert db.execute(text("SELECT @@LOCK_TIMEOUT")).scalar() == 5000
    finally:
        generator.close()


def test_replaced_connection_gets_the_timeouts_again(real_db):
    with engine.connect() as connection:
        old = connection.connection.dbapi_connection
        connection.invalidate()             # like a failed pre-ping / recycle

    with engine.connect() as connection:
        assert connection.connection.dbapi_connection is not old
        assert lock_timeout(connection) == 5000
        assert connection.connection.dbapi_connection.timeout == 30


def test_query_timeout_cancels_a_long_query(real_db):
    """pyodbc's timeout really stops a query (1 s here, to keep it fast)."""
    with engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        raw.timeout = 1
        try:
            start = time.perf_counter()
            with pytest.raises(Exception) as error:
                connection.execute(text("WAITFOR DELAY '00:00:05'"))
            elapsed = time.perf_counter() - start
        finally:
            connection.invalidate()         # never reuse the 1 s connection

    assert isinstance(error.value.orig, pyodbc.OperationalError)
    assert "HYT00" in str(error.value.orig)          # Query timeout expired
    assert elapsed < 4


def test_lock_timeout_stops_waiting_for_a_lock(real_db):
    """
    Session A holds a lock on a global temp table (tempdb only).
    Session B, with the app's settings, gives up after 5 s with error
    1222 instead of waiting forever.
    """
    holder = engine.raw_connection()
    try:
        cursor = holder.cursor()
        cursor.execute("CREATE TABLE ##db_timeout_test (id int)")
        holder.commit()
        cursor.execute("INSERT INTO ##db_timeout_test VALUES (1)")   # open transaction: X lock

        with engine.connect() as waiter:
            start = time.perf_counter()
            with pytest.raises(Exception) as error:
                waiter.execute(text("SELECT * FROM ##db_timeout_test"))
            elapsed = time.perf_counter() - start
            waiter.invalidate()
    finally:
        holder.rollback()
        cursor.execute("DROP TABLE ##db_timeout_test")
        holder.commit()
        holder.close()

    assert "1222" in str(error.value.orig)           # Lock request time out period exceeded
    assert 4 <= elapsed < 10
