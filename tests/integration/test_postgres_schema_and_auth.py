"""Live PostgreSQL (Supabase) integration tests for schema, Argon2id auth, and OTP resets."""

from __future__ import annotations

import os
import secrets
import uuid

import pytest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import get_active_dataset_summary
from careerlens.db.repositories import get_privacy_preferences, list_active_occupations
from careerlens.db.schema import EXPECTED_TABLES, init_database
from careerlens.nlp.matcher import load_active_occupation_profiles
from careerlens.security.auth import (
    OTP_REQUEST_NEUTRAL_MESSAGE,
    AuthenticationError,
    authenticate_user,
    complete_otp_password_reset,
    register_user,
    request_password_reset_otp,
    verify_password_reset_otp,
)
from careerlens.security.email_provider import EmailSendResult


def _pg_settings_or_skip():
    pytest.importorskip("psycopg")
    pg_url = os.environ.get("CAREERLENS_TEST_PG_URL", "").strip()
    if not pg_url:
        pytest.skip("Set CAREERLENS_TEST_PG_URL to execute live PostgreSQL integration tests.")
    return load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_BACKEND": "postgres",
            "CAREERLENS_DB_URL": pg_url,
            "CAREERLENS_DB_OWNER_URL": os.environ.get("CAREERLENS_TEST_PG_OWNER_URL", pg_url),
            "CAREERLENS_OTP_PEPPER": os.environ.get("CAREERLENS_OTP_PEPPER")
            or secrets.token_urlsafe(32),
            "EMAIL_PROVIDER": "resend",
            "EMAIL_FROM_ADDRESS": "noreply@careerlens.example.in",
            "RESEND_API_KEY": "re_live_pg_integration_dummy",
        }
    )


class _Sink:
    def __init__(self) -> None:
        self.otp = ""

    def send_password_reset_otp(self, *, to_email: str, otp_code: str, expires_minutes: int) -> EmailSendResult:
        del to_email, expires_minutes
        self.otp = otp_code
        return EmailSendResult(ok=True, provider="sink", message_id="pg_test")


def test_postgres_schema_auth_and_otp_reset() -> None:
    """Verify PostgreSQL schema initialization, Argon2id auth, and OTP password reset."""
    settings = _pg_settings_or_skip()
    assert len(EXPECTED_TABLES) == 33
    init_database(settings)

    suffix = uuid.uuid4().hex[:8]
    uname = f"pguser_{suffix}"
    email = f"pguser_{suffix}@example.in"
    user = register_user(
        settings,
        username=uname,
        email=email,
        full_name="Postgres User",
        password="InitialPgPassword123!",
        require_manual_approval=False,
    )
    assert user.id > 0

    authed = authenticate_user(settings, identifier=email.upper(), password="InitialPgPassword123!")
    assert authed.id == user.id
    assert (
        authenticate_user(
            settings,
            identifier=f"  @{uname.upper()}  ",
            password="InitialPgPassword123!",
        ).id
        == user.id
    )
    for bad_identifier in (f"@@{uname}", f"@{email}"):
        with pytest.raises(AuthenticationError):
            authenticate_user(
                settings,
                identifier=bad_identifier,
                password="InitialPgPassword123!",
            )

    sink = _Sink()
    out = request_password_reset_otp(settings, email=email, settings=settings, email_provider=sink)
    assert out.delivery_status == "sent"
    proof = verify_password_reset_otp(settings, email=email, otp_code=sink.otp, settings=settings)

    # Replaying the already-verified OTP must fail cleanly
    with pytest.raises(AuthenticationError):
        verify_password_reset_otp(settings, email=email, otp_code=sink.otp, settings=settings)

    # Wrong proof fails without unlocking reset
    with pytest.raises(AuthenticationError):
        complete_otp_password_reset(
            settings,
            email=email,
            reset_proof="wrong-proof-once",
            new_password="UpdatedPgPassword123!",
            settings=settings,
        )

    complete_otp_password_reset(
        settings,
        email=email,
        reset_proof=proof,
        new_password="UpdatedPgPassword123!",
        settings=settings,
    )
    assert authenticate_user(settings, identifier=uname, password="UpdatedPgPassword123!").id == user.id

    # Unknown-email probes must stay neutral and must not block subsequent valid OTPs
    for idx in range(5):
        probe = request_password_reset_otp(
            settings,
            email=f"unknown_{suffix}_{idx}@example.in",
            settings=settings,
            email_provider=sink,
        )
        assert probe.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE
        assert probe.delivery_status == "suppressed"

    # PostgreSQL BOOLEAN queries and privacy preferences work cleanly
    prefs = get_privacy_preferences(settings, actor=user, target_user_id=user.id)
    assert isinstance(prefs["consent_external_ai"], bool)
    assert get_active_dataset_summary(settings) is None or isinstance(
        get_active_dataset_summary(settings), dict
    )
    assert isinstance(load_active_occupation_profiles(settings), tuple)


def test_postgres_list_active_occupations_filters_and_grouping() -> None:
    """Verify list_active_occupations satisfies strict PostgreSQL GROUP BY across filters."""
    settings = _pg_settings_or_skip()

    unfiltered = list_active_occupations(settings)
    assert isinstance(unfiltered, list)
    for row in unfiltered:
        assert "category_name" in row
        assert "category_slug" in row
        assert "version_tag" in row
        assert isinstance(int(row["essential_skill_count"]), int)
        assert isinstance(int(row["optional_skill_count"]), int)

    cat_name = unfiltered[0]["category_name"] if unfiltered else "Software Engineering"
    by_category = list_active_occupations(settings, category_name=cat_name)
    assert isinstance(by_category, list)
    assert all(r["category_name"] == cat_name for r in by_category)

    search_term = unfiltered[0]["title"].split()[0] if unfiltered else "developer"
    by_search = list_active_occupations(settings, search_query=search_term)
    assert isinstance(by_search, list)
    if unfiltered:
        assert len(by_search) >= 1
