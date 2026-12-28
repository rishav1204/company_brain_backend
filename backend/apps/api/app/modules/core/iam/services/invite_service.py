import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from app.modules.core.iam.events.user_events import emit_user_created, emit_user_invited
from app.modules.core.iam.repositories import role_repo, user_repo
from app.modules.core.iam.services.password_service import hash_password
from app.modules.core.iam.validators.password_validator import validate_password_strength
from app.services.db import get_db_conn, set_rls_org

INVITE_TTL_HOURS = 72


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_invite(
    *,
    org_id: str,
    email: str,
    role_name: str,
    invited_by: str,
    trace_id: str,
    company_id: str | None = None,
    branch_id: str | None = None,
) -> dict:
    role = role_repo.get_role_by_name(org_id, role_name)
    if not role:
        raise ValueError("Role not found")
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=INVITE_TTL_HOURS)
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS n FROM core.user_invites WHERE org_id = %s::uuid AND status = 'pending' AND expires_at > now()",
                (org_id,),
            )
            pending = int(cur.fetchone()["n"])
            from app.modules.platform.billing.services.usage_service import usage_service

            # open invites hold a seat, so an org cannot invite past its licence
            usage_service.check_quota(org_id, "max_users", increment=1 + pending)
            cur.execute(
                """
                INSERT INTO core.user_invites (
                    org_id, email, role_id, company_id, branch_id,
                    token_hash, expires_at, invited_by, status
                )
                VALUES (%s::uuid, %s, %s::uuid, %s::uuid, %s::uuid, %s, %s, %s::uuid, 'pending')
                RETURNING id::text AS id, email, expires_at
                """,
                (
                    org_id,
                    email.strip().lower(),
                    role["id"],
                    company_id,
                    branch_id,
                    _hash_token(raw_token),
                    expires_at,
                    invited_by,
                ),
            )
            row = cur.fetchone()
        conn.commit()
    emit_user_invited(org_id=org_id, invite_id=row["id"], email=row["email"], trace_id=trace_id)
    return {
        "invite_id": row["id"],
        "email": row["email"],
        "invite_token": raw_token,
        "expires_at": row["expires_at"],
        "email_sent": send_invite_email(org_id, row["email"], raw_token),
    }


def resend_invite(*, org_id: str, invite_id: str) -> dict:
    """New link for a pending invite; the old link stops working."""
    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=INVITE_TTL_HOURS)
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE core.user_invites SET token_hash = %s, expires_at = %s
                WHERE id = %s::uuid AND org_id = %s::uuid AND status = 'pending'
                RETURNING id::text AS id, email, expires_at
                """,
                (_hash_token(raw_token), expires_at, invite_id, org_id),
            )
            row = cur.fetchone()
        conn.commit()
    if not row:
        raise ValueError("No pending invite with that id")
    return {
        "invite_id": row["id"],
        "email": row["email"],
        "invite_token": raw_token,
        "expires_at": row["expires_at"],
        "email_sent": send_invite_email(org_id, row["email"], raw_token),
    }


def send_invite_email(org_id: str, email: str, token: str) -> bool:
    """Email the accept-invite link. False when no provider is set or it fails; the caller still gets the token."""
    from app.core.config import settings
    from app.modules.platform.notifications.services.email_service import email_service
    from app.services.logger import log_event

    org_name = "your company"
    try:
        from app.modules.core.iam.repositories import organization_repo

        org_name = (organization_repo.get_organization(org_id) or {}).get("name") or org_name
    except Exception:
        pass
    link = f"{settings.app_public_base_url.rstrip('/')}/accept-invite?token={token}"
    try:
        email_service.send_email(
            to=email,
            subject=f"You're invited to {org_name} on FLORA",
            body=(
                f"You have been invited to {org_name} on FLORA.\n\n"
                f"Open this link to set your password and sign in (valid {INVITE_TTL_HOURS} hours):\n{link}\n\n"
                "If you were not expecting this, ignore this email."
            ),
        )
        return True
    except Exception as exc:
        log_event("iam.invite.email_failed", org_id=org_id, detail=str(exc)[:200])
        return False


def accept_invite(*, invite_token: str, password: str, display_name: str, trace_id: str) -> dict:
    validate_password_strength(password)
    token_hash = _hash_token(invite_token)
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            # no org is known yet and user_invites is under RLS: see migration 095
            cur.execute(
                """
                SELECT id::text AS id, org_id::text AS org_id, email, role_id::text AS role_id,
                       company_id::text AS company_id, branch_id::text AS branch_id, expires_at, status
                FROM core.lookup_pending_invite(%s)
                """,
                (token_hash,),
            )
            invite = cur.fetchone()
    if not invite:
        raise ValueError("Invalid or expired invite")
    if invite["expires_at"] < datetime.now(timezone.utc):
        raise ValueError("Invite expired")

    org_id = invite["org_id"]
    user = user_repo.create_user(
        org_id=org_id,
        email=invite["email"],
        display_name=display_name,
        password_hash=hash_password(password),
    )
    user_repo.assign_role(
        org_id=org_id,
        user_id=user["id"],
        role_id=invite["role_id"],
        company_id=invite.get("company_id"),
        branch_id=invite.get("branch_id"),
    )
    with get_db_conn() as conn:
        set_rls_org(conn, org_id)
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE core.user_invites
                SET status = 'accepted', accepted_at = NOW()
                WHERE id = %s::uuid
                """,
                (invite["id"],),
            )
    emit_user_created(org_id=org_id, user_id=user["id"], email=user["email"], trace_id=trace_id)
    return user
