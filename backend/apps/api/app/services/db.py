from __future__ import annotations

import logging
import threading
import time
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

import psycopg
from psycopg.rows import dict_row

from app.core.config import settings

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

logger = logging.getLogger(__name__)

_pool: ConnectionPool | None = None


def _dsn() -> str:
    return getattr(settings, "postgres_dsn", "") or ""


def _connection_dsn() -> str:
    dsn = _dsn()
    if not dsn:
        raise RuntimeError("POSTGRES_DSN is required for production data layer")
    if settings.postgres_require_tls and "sslmode=" not in dsn.lower():
        separator = "&" if "?" in dsn else "?"
        dsn = f"{dsn}{separator}sslmode=require"
    return dsn


# The pool hands connections out in rotation, so under light traffic each one idles a while.
# Neon drops idle connections only when compute suspends (5 minutes), so 60 s is safe.
_CHECK_IDLE_AFTER_SECONDS = 60.0
_last_returned: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _check_pool_connection(conn) -> None:
    """Discard stale connections (common with Neon pooler idle timeouts).

    Each probe costs several network round trips to a remote database, so only
    connections that sat idle long enough to have been dropped are probed.
    """
    last = _last_returned.get(conn)
    if last is not None and time.monotonic() - last < _CHECK_IDLE_AFTER_SECONDS:
        return
    from psycopg_pool import ConnectionPool

    conn.rollback()
    ConnectionPool.check_connection(conn)  # one empty query in autocommit: a single round trip


def _reset_pool_connection(conn) -> None:
    conn.rollback()
    _last_returned[conn] = time.monotonic()


_pool_lock = threading.Lock()


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is not None:
        return _pool
    with _pool_lock:  # concurrent first requests used to each open a pool of their own
        if _pool is not None:
            return _pool
        from psycopg_pool import ConnectionPool

        _pool = ConnectionPool(
            conninfo=_connection_dsn(),
            min_size=settings.postgres_pool_min,
            max_size=settings.postgres_pool_max,
            kwargs={"row_factory": dict_row, "connect_timeout": 15},
            check=_check_pool_connection,
            reset=_reset_pool_connection,
            max_lifetime=600,
            max_idle=120,
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def get_db_conn():
    joined = _unit.get()
    if joined is not None:  # inside single_transaction: share its connection and transaction
        yield joined.proxy
        return
    pool = _get_pool()
    with pool.connection() as conn:
        conn.autocommit = False
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


class _JoinedConnection:
    """The unit's connection as seen by code inside it: commit and rollback belong to the unit, not to them."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass  # an error still aborts the transaction; single_transaction refuses to commit it

    def __getattr__(self, name):
        return getattr(self._conn, name)


class _Unit:
    def __init__(self, conn, org_id: str) -> None:
        self.proxy = _JoinedConnection(conn)
        self.org_id = org_id
        self.after_commit: list = []


_unit: ContextVar[_Unit | None] = ContextVar("db_unit", default=None)


@contextmanager
def single_transaction(org_id: str):
    """Run a unit of work on one connection and one transaction: every get_db_conn inside joins it, so a
    multi-step write (approve, post, mark, publish) costs one BEGIN and one COMMIT instead of one per step
    (each is a round trip) and either all of it lands or none of it does. Nested calls join the outer unit."""
    if _unit.get() is not None:
        yield
        return
    normalized = str(org_id or "").strip()
    with get_db_conn() as conn:
        set_rls_org(conn, normalized)
        unit = _Unit(conn, normalized)
        token = _unit.set(unit)
        try:
            yield
            from psycopg import pq

            if conn.pgconn.transaction_status == pq.TransactionStatus.INERROR:
                # a step's SQL error was swallowed; COMMIT would silently roll everything back
                raise psycopg.OperationalError("a step failed inside the transaction; nothing was saved")
        finally:
            _unit.reset(token)
    for callback in unit.after_commit:  # only reached when the COMMIT above succeeded
        try:
            callback()
        except Exception:
            logger.exception("after-commit callback failed")


def after_commit(callback) -> bool:
    """Defer callback until the surrounding single_transaction commits. False (not deferred) outside one."""
    unit = _unit.get()
    if unit is None:
        return False
    unit.after_commit.append(callback)
    return True


def set_rls_org(conn, org_id: str) -> None:
    normalized = str(org_id or "").strip()
    if not normalized:
        raise ValueError("org_id is required for tenant-scoped database access")
    unit = _unit.get()
    if unit is not None and conn is unit.proxy:
        if normalized != unit.org_id:
            raise PermissionError("another organisation's data inside one transaction")
        return  # set once when the unit began
    if _begin_with_org(conn, normalized):
        return
    with conn.cursor() as cur:
        cur.execute("SELECT set_config('app.current_org', %s, true)", (normalized,))


def ensure_rls_org(conn, org_id: str) -> None:
    """For writers that join the caller's open transaction: the caller set the tenant when it began, so
    setting it again only costs a round trip. Sets it when no transaction is open yet."""
    from psycopg import pq

    pgconn = getattr(conn, "pgconn", None)
    if pgconn is not None and pgconn.transaction_status == pq.TransactionStatus.INTRANS:
        return
    set_rls_org(conn, org_id)


def _begin_with_org(conn, org_id: str) -> bool:
    """BEGIN and set the tenant in one round trip instead of two (psycopg sends BEGIN on its own otherwise).

    psycopg skips its implicit BEGIN when the server already reports an open transaction, so the rest
    of the unit of work, commit and rollback behave exactly as before. Only for a fresh transaction on a
    plain connection; the org id goes in as a literal, so it must parse as a UUID.
    """
    from uuid import UUID

    from psycopg import pq

    pgconn = getattr(conn, "pgconn", None)  # test doubles have none
    if pgconn is None or getattr(conn, "autocommit", True) is not False:
        return False
    if pgconn.transaction_status != pq.TransactionStatus.IDLE:
        return False
    try:
        literal = str(UUID(org_id))
    except ValueError:
        return False
    result = pgconn.exec_(f"BEGIN; SELECT set_config('app.current_org', '{literal}', true)".encode())
    if result.status != pq.ExecStatus.TUPLES_OK:
        raise psycopg.OperationalError((result.error_message or b"").decode(errors="replace") or "set tenant failed")
    return True
