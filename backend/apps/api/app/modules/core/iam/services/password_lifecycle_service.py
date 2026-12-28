import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from app.core.config import settings
from app.modules.core.iam.repositories import session_repo, user_repo
from app.modules.core.iam.services.auth_audit_service import record_auth_event
from app.modules.core.iam.services.password_service import hash_password, verify_password
from app.modules.core.iam.validators.password_validator import validate_password_strength


class PasswordLifecycleError(Exception):
    pass


def change_password(
    *,
    org_id: str,
    user_id: str,
    current_password: str,
    new_password: str,
    current_session_id: str | None = None,
) -> None:
    user = user_repo.get_by_id(org_id, user_id)
    if not user:
        raise PasswordLifecycleError("User not found")
    full = user_repo.get_by_email(user["email"])
    if not full or not verify_password(current_password, full.get("password_hash")):
        record_auth_event(event="password_change", success=False, org_id=org_id, user_id=user_id, reason="invalid_current")
        raise PasswordLifecycleError("Current password is incorrect")
    validate_password_strength(new_password)
    new_hash = hash_password(new_password)
    if user_repo.password_in_history(user_id, new_hash):
        raise PasswordLifecycleError("Password was used recently")
    user_repo.update_password(org_id, user_id, new_hash)
    session_repo.revoke_all_for_user(org_id, user_id)
    if current_session_id:
        session_repo.revoke_session(org_id, current_session_id)
    record_auth_event(event="password_change", success=True, org_id=org_id, user_id=user_id)


def request_password_reset(email: str) -> str | None:
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    user = user_repo.issue_reset_token(email, token_hash, expires)
    if not user:
        return None
    record_auth_event(
        event="password_reset_request",
        success=True,
        org_id=user["org_id"],
        user_id=user["user_id"],
        metadata={"email": email},
    )
    _send_reset_email(user["email"], raw_token)
    return raw_token


def confirm_password_reset(token: str, new_password: str) -> None:
    # check strength first: a weak password must not use up the link
    try:
        validate_password_strength(new_password)
    except ValueError as exc:
        raise PasswordLifecycleError(str(exc)) from exc
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = user_repo.consume_reset_token(token_hash)
    if not row:
        record_auth_event(event="password_reset_confirm", success=False, reason="invalid_token")
        raise PasswordLifecycleError("Invalid or expired reset token")
    user_id, org_id = row["user_id"], row["org_id"]
    new_hash = hash_password(new_password)
    user_repo.update_password(org_id, user_id, new_hash)
    session_repo.revoke_all_for_user(org_id, user_id)
    record_auth_event(event="password_reset_confirm", success=True, org_id=org_id, user_id=user_id)


def _send_reset_email(email: str, token: str) -> None:
    if not settings.password_reset_email_enabled:
        return
    try:
        from app.modules.platform.notifications.services.email_service import email_service

        reset_url = f"{settings.app_public_base_url.rstrip('/')}/reset-password?token={token}"
        email_service.send_email(
            to=email,
            subject="Reset your FLORA password",
            body=(
                "Someone asked to reset the password for this FLORA account.\n\n"
                f"Open this link to choose a new password (valid 1 hour):\n{reset_url}\n\n"
                "If it wasn't you, ignore this email; your password stays the same."
            ),
        )
    except Exception as exc:
        # never fail the request: a 500 only for real accounts would reveal which emails have one
        from app.services.logger import log_event

        log_event("iam.password_reset.email_failed", detail=str(exc)[:200])
