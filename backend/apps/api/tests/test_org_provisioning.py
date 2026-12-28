from __future__ import annotations

import sqlite3
import uuid

import pytest

from app.modules.core.iam.services.standard_roles import ROLE_PERMISSION_RULES, STANDARD_ROLES

CATALOG = [  # (permission_key, action, resource)
    ("platform.admin", "admin", "platform"),
    ("org.admin", "admin", "org"),
    ("organization.read", "read", "organization"),
    ("ops.queue.manage", "manage", "ops"),
    ("invoice.read", "read", "invoice"),
    ("invoice.create", "create", "invoice"),
    ("payment.approve", "approve", "payment"),
    ("bank.reconcile", "reconcile", "bank"),
    ("journal.post", "post", "journal"),
    ("platform.usage.read", "read", "platform"),
]


def _granted(role: str) -> set[str]:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE p (permission_key, action, resource)")
    db.executemany("INSERT INTO p VALUES (?, ?, ?)", CATALOG)
    return {r[0] for r in db.execute(f"SELECT permission_key FROM p WHERE {ROLE_PERMISSION_RULES[role]}")}


def test_no_standard_role_gets_platform_admin() -> None:
    assert all("platform.admin" not in _granted(role) for role in ROLE_PERMISSION_RULES)


def test_least_privilege_shape() -> None:
    assert "org.admin" in _granted("tenant_admin") and "org.admin" in _granted("cfo")
    assert "org.admin" not in _granted("controller") and "ops.queue.manage" not in _granted("cfo")
    assert _granted("auditor") == {k for k, action, _ in CATALOG if action == "read"}
    assert "payment.approve" in _granted("ap_manager") and "platform.usage.read" not in _granted("ap_manager")
    assert _granted("ap_executive") == {"invoice.read", "invoice.create", "organization.read"}
    assert set(ROLE_PERMISSION_RULES) <= {name for name, _, _ in STANDARD_ROLES}


class _Cur:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.log.append(("sql", sql.split()[0:3], params))

    def fetchone(self):
        org_id = next(e[2] for e in self.log if e[0] == "sql" and e[1][:2] == ["INSERT", "INTO"])[0]
        return {"id": org_id}


class _Conn(_Cur):
    def cursor(self):
        return _Cur(self.log)


def test_new_org_is_inserted_as_the_current_org_with_its_roles(monkeypatch) -> None:
    from app.modules.core.iam.repositories import organization_repository as mod
    from app.modules.core.iam.services import standard_roles

    log: list = []
    monkeypatch.setattr(mod, "get_db_conn", lambda: _Conn(log))
    monkeypatch.setattr(mod, "set_rls_org", lambda conn, org: log.append(("rls", org)))
    monkeypatch.setattr(standard_roles, "create_standard_roles", lambda cur, org: log.append(("roles", org)))
    monkeypatch.setattr(standard_roles, "apply_role_permissions", lambda cur, org: log.append(("grants", org)))

    row = mod.OrganizationRepository().create_organization("Acme", "Acme", standard_roles=True)
    kinds = [entry[0] for entry in log]
    assert kinds == ["rls", "sql", "roles", "grants"]  # RLS admits the row only when its id is the current org
    assert log[0][1] == row["id"] == log[2][1] and log[1][2][2] == "acme"


def test_invite_accept_uses_a_uuid_trace_id(monkeypatch) -> None:
    from app.modules.core.iam.routes import invite_routes

    seen = {}

    def fake_accept(**kw):
        seen.update(kw)
        return {"id": "u", "email": "e", "org_id": "o"}

    monkeypatch.setattr(invite_routes, "accept_invite", fake_accept)
    out = invite_routes.accept_user_invite(invite_routes.AcceptInviteRequest(invite_token="t", password="p", display_name="d"))
    uuid.UUID(seen["trace_id"])  # events store it in a uuid column
    assert out["request_id"] == seen["trace_id"]


def test_create_org_route_requires_platform_admin() -> None:
    import inspect

    from app.modules.core.iam.routes import admin_routes

    guard = inspect.signature(admin_routes.create_organization).parameters["context"].default.dependency
    assert "platform.admin" in [c.cell_contents for c in guard.__closure__ or []]


@pytest.mark.parametrize("email", ["bad", "a@b", "a b@c.co"])
def test_admin_email_is_validated(email) -> None:
    from pydantic import ValidationError

    from app.modules.core.iam.routes.admin_routes import CreateOrganizationRequest

    with pytest.raises(ValidationError):
        CreateOrganizationRequest(name="n", slug="s", admin_email=email)


def test_new_permissions_go_to_matching_standard_roles_only_when_unheld() -> None:
    from app.modules.core.iam.services import standard_roles

    class Cur:
        def __init__(self, orphans):
            self.orphans, self.sql, self.rowcount, self._rows = orphans, [], 0, []

        def execute(self, sql, params=None):
            self.sql.append((sql, params))
            if "to_regclass" in sql:
                self._rows = [(True,)]
            elif "NOT EXISTS" in sql:
                self._rows = [(i,) for i in self.orphans]
            else:
                self.rowcount = 1

        def fetchone(self):
            return self._rows[0]

        def fetchall(self):
            return self._rows

    none = Cur([])
    assert standard_roles.grant_new_permissions(none) == 0
    assert not any("INSERT" in s for s, _ in none.sql)  # nothing new: no grants touched

    cur = Cur(["p-new"])
    assert standard_roles.grant_new_permissions(cur) == len(standard_roles.ROLE_PERMISSION_RULES)
    inserts = [(s, p) for s, p in cur.sql if "INSERT" in s]
    assert all(p[0] == ["p-new"] for _, p in inserts)
    assert not any("DELETE" in s for s, _ in cur.sql)  # add-only
    assert all("platform.admin" not in s or "<>" in s or "NOT IN" in s for s, _ in inserts)
