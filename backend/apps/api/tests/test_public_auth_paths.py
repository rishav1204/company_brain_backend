"""Pages opened from an email run signed out; their API calls must not need a token."""
from app.core.config import settings
from app.middleware import _is_public_path


def test_signed_out_auth_paths_are_public():
    for path in ("/auth/invite/accept", "/auth/password/reset/request", "/auth/password/reset/confirm"):
        assert _is_public_path(f"{settings.api_prefix}{path}"), path
    assert not _is_public_path(f"{settings.api_prefix}/auth/password/change")
