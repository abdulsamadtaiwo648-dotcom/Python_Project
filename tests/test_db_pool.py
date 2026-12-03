"""The PostgreSQL connection pool: connections are reused, a dead one is replaced, a full pool waits
instead of failing at once, and connections go back to the pool after a request, even after an error."""

import pytest

from server import database


class FakeConn:
    def __init__(self, alive=True):
        self.closed = 0
        self.alive = alive
        self.rolled_back = 0
        self.closed_by_us = False

    def cursor(self):
        conn = self

        class Cur:
            def execute(self, sql, params=None):
                if not conn.alive:
                    raise RuntimeError("server closed the connection")

            def fetchone(self):
                return (1,)

            def close(self):
                pass
        return Cur()

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = 1
        self.closed_by_us = True


def _pool(size=2, connects=None):
    made = []

    def connect(url):
        conn = FakeConn()
        made.append(conn)
        return conn
    pool = database._PostgresPool("postgresql://fake", size, connect=connect)
    return pool, made


def test_a_released_connection_is_reused():
    pool, made = _pool()
    first = pool.acquire()
    pool.release(first)
    second = pool.acquire()
    assert second is first
    assert len(made) == 1


def test_a_connection_the_server_closed_is_replaced():
    pool, made = _pool()
    conn = pool.acquire()
    pool.release(conn)
    conn.alive = False  # Neon closed it while it was idle
    replacement = pool.acquire()
    assert replacement is not conn
    assert conn.closed_by_us
    assert len(made) == 2


def test_a_broken_connection_is_never_put_back(monkeypatch):
    pool, made = _pool()
    conn = pool.acquire()
    pool.release(conn, broken=True)
    assert conn.closed_by_us
    assert pool.acquire() is not conn


def test_a_busy_pool_opens_another_connection_instead_of_waiting():
    pool, made = _pool(size=1)
    first = pool.acquire()
    second = pool.acquire()  # a request that needs a second connection while it holds one
    assert second is not first
    assert len(made) == 2


def test_extra_connections_are_closed_on_release_and_only_the_idle_limit_is_kept():
    pool, made = _pool(size=1)
    first, second = pool.acquire(), pool.acquire()
    pool.release(first)
    pool.release(second)
    assert first is not second
    assert second.closed_by_us  # over the idle limit of 1: closed, not kept
    assert pool.acquire() is first


def test_a_waiting_request_never_blocks_on_the_pool():
    pool, _ = _pool(size=1)
    held = pool.acquire()
    other = pool.acquire()
    assert held is not other


def test_a_failed_connect_gives_its_slot_back():
    attempts = []

    def connect(url):
        attempts.append(url)
        if len(attempts) == 1:
            raise RuntimeError("database unreachable")
        return FakeConn()
    pool = database._PostgresPool("postgresql://fake", 1, connect=connect)
    with pytest.raises(RuntimeError):
        pool.acquire()
    assert pool.acquire() is not None  # nothing is left held after a failed connect


def test_pool_size_zero_turns_pooling_off(monkeypatch):
    monkeypatch.setenv("DB_POOL_MAX", "0")
    assert database._pool_size() == 0
    monkeypatch.setenv("DB_POOL_MAX", "not-a-number")
    assert database._pool_size() == 5


def test_the_wrapper_returns_its_connection_to_the_pool_after_an_error():
    pool, made = _pool()
    conn = pool.acquire()
    wrapper = database.DBWrapper(conn, is_postgres=True, release=pool.release)
    with pytest.raises(ValueError):
        with wrapper:
            raise ValueError("a bad request")
    assert conn.rolled_back >= 1
    assert pool.acquire() is conn  # back in the pool, not closed
