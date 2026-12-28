from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import psycopg
import pytest
from psycopg import pq

from app.services import db


class _Conn:
    def __init__(self, log):
        self.log, self.autocommit = log, True
        self.pgconn = SimpleNamespace(transaction_status=pq.TransactionStatus.IDLE, exec_=self._exec)

    def _exec(self, sql):
        self.log.append("BEGIN+org")
        self.pgconn.transaction_status = pq.TransactionStatus.INTRANS
        return SimpleNamespace(status=pq.ExecStatus.TUPLES_OK)

    def commit(self):
        self.log.append("COMMIT")

    def rollback(self):
        self.log.append("ROLLBACK")


@pytest.fixture()
def conns(monkeypatch):
    log, made = [], []

    @contextmanager
    def connection():
        conn = _Conn(log)
        made.append(conn)
        yield conn

    monkeypatch.setattr(db, "_get_pool", lambda: SimpleNamespace(connection=connection))
    return log, made


ORG = "44444444-4444-4444-8444-444444444444"


def test_steps_share_one_connection_and_one_commit(conns) -> None:
    log, made = conns
    ran = []
    with db.single_transaction(ORG):
        for _ in range(3):
            with db.get_db_conn() as conn:
                db.set_rls_org(conn, ORG)
                conn.commit()  # a step's own commit belongs to the unit
        db.after_commit(lambda: ran.append(log.count("COMMIT")))
        assert ran == []
    assert len(made) == 1 and log == ["BEGIN+org", "COMMIT"]
    assert ran == [1]  # side effects run after the commit


def test_failure_rolls_back_everything_and_skips_side_effects(conns) -> None:
    log, _ = conns
    ran = []
    with pytest.raises(ValueError):
        with db.single_transaction(ORG):
            db.after_commit(lambda: ran.append(1))
            raise ValueError("posting failed")
    assert log == ["BEGIN+org", "ROLLBACK"] and ran == []


def test_swallowed_sql_error_is_not_committed(conns) -> None:
    log, made = conns
    with pytest.raises(psycopg.OperationalError):
        with db.single_transaction(ORG):
            made[0].pgconn.transaction_status = pq.TransactionStatus.INERROR
    assert "COMMIT" not in log


def test_another_org_inside_the_unit_is_refused(conns) -> None:
    with pytest.raises(PermissionError):
        with db.single_transaction(ORG):
            with db.get_db_conn() as conn:
                db.set_rls_org(conn, "11111111-1111-4111-8111-111111111111")


def test_outside_a_unit_after_commit_is_not_deferred() -> None:
    assert db.after_commit(lambda: None) is False
