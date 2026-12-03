"""Beta release gates: one auth path, explicit stubs, beta profile waivers."""

from app.core.config import settings
from app.core.security_validation import validate_prod_security
from app.modules.platform.integrations.connectors.connector_errors import stub_or_fail


def test_stub_mode_uses_stub_and_production_mode_refuses() -> None:
    prev_env = settings.app_env
    prev_mode = settings.integrations_mode
    try:
        settings.app_env = "prod"
        settings.integrations_mode = "stub"
        assert stub_or_fail(lambda: "stub-result", operation="bank.execute_payment") == "stub-result"

        settings.integrations_mode = "production"
        try:
            stub_or_fail(lambda: "stub-result", operation="bank.execute_payment")
            raised = False
        except RuntimeError as exc:
            raised = True
            assert "stub fallback is disabled" in str(exc)
        assert raised
    finally:
        settings.app_env = prev_env
        settings.integrations_mode = prev_mode


def test_production_timeout_does_not_fall_back_to_stub() -> None:
    prev_env = settings.app_env
    prev_mode = settings.integrations_mode
    settings.app_env = "prod"
    settings.integrations_mode = "production"
    try:
        try:
            stub_or_fail(lambda: "stub-result", operation="gstn.submit_return", exc=TimeoutError("timed out"))
            raised = False
        except RuntimeError as exc:
            raised = True
            assert "production mode" in str(exc)
        assert raised
    finally:
        settings.app_env = prev_env
        settings.integrations_mode = prev_mode


def _prod_ready_settings() -> dict:
    return {
        "app_env": "prod",
        "jwt_secret": "a" * 64,
        "auth_mode": "bearer_only",
        "oidc_enabled": False,
        "allow_password_auth_in_prod": True,
        "api_key_pepper": "pepper",
        "redis_url": "redis://default:secret@redis.internal:6379",
        "redis_require_tls": False,
        "neo4j_password": "real-neo4j-password",
        "iam_skip_mfa_in_dev": False,
        "integrations_credentials_key": "integration-key",
        "erp_require_company_id": True,
        "integrations_mode": "stub",
        "clamav_enabled": False,
        "deploy_profile": "beta",
        "dev_auth_routes_enabled_flag": False,
    }


def test_beta_profile_starts_without_clamav_or_redis_tls(monkeypatch) -> None:
    for key, value in _prod_ready_settings().items():
        if key == "dev_auth_routes_enabled_flag":
            continue
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(settings, "enable_dev_auth_routes", False)
    ok, issues = validate_prod_security()
    assert ok, issues


def test_strict_production_still_requires_clamav_and_redis_tls(monkeypatch) -> None:
    for key, value in _prod_ready_settings().items():
        if key == "dev_auth_routes_enabled_flag":
            continue
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(settings, "deploy_profile", "production")
    monkeypatch.setattr(settings, "enable_dev_auth_routes", False)
    monkeypatch.setattr(settings, "oidc_enabled", True)
    ok, issues = validate_prod_security()
    assert not ok
    assert "clamav_not_enabled_in_prod" in issues
    assert "redis_tls_not_required_in_prod" in issues
