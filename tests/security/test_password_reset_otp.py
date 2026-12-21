"""Security & concurrency regression tests for 6-digit Email OTP password reset."""

from __future__ import annotations

import logging
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from views.auth_view import dispatch_auth_submission

from careerlens.config import load_settings
from careerlens.db.admin_ops import update_system_setting
from careerlens.db.connection import get_connection, transaction
from careerlens.db.schema import init_database
from careerlens.security.auth import (
    OTP_REQUEST_NEUTRAL_MESSAGE,
    AuthenticationError,
    AuthValidationError,
    EmailDeliveryError,
    authenticate_user,
    complete_otp_password_reset,
    compute_email_hmac,
    compute_totp_code,
    enable_admin_mfa,
    generate_totp_secret,
    issue_password_reset_token,
    redeem_password_reset_token,
    register_user,
    request_password_reset_otp,
    verify_password_reset_otp,
)
from careerlens.security.email_provider import EmailDeliveryProvider, EmailSendResult


class _CaptureEmailProvider:
    """Deterministic in-memory mail sink for testing OTP dispatch & failure rollback."""

    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.sent: list[dict[str, object]] = []

    def send_password_reset_otp(
        self,
        *,
        to_email: str,
        otp_code: str,
        expires_minutes: int,
    ) -> EmailSendResult:
        if self.should_fail:
            raise EmailDeliveryError("Simulated Resend HTTP 502 outage")
        self.sent.append(
            {
                "to_email": to_email,
                "otp_code": otp_code,
                "expires_minutes": expires_minutes,
            }
        )
        return EmailSendResult(ok=True, provider="mock_resend", message_id="msg_test_1")


def _otp_settings(tmp_path: Path):
    pepper = secrets.token_urlsafe(32)
    return load_settings(
        environ={
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_DB_PATH": str(tmp_path / "otp_test.db"),
            "CAREERLENS_UPLOADS_DIR": str(tmp_path / "uploads"),
            "CAREERLENS_BACKUPS_DIR": str(tmp_path / "backups"),
            "CAREERLENS_LOGS_DIR": str(tmp_path / "logs"),
            "CAREERLENS_OTP_PEPPER": pepper,
            "EMAIL_PROVIDER": "resend",
            "EMAIL_FROM_ADDRESS": "noreply@careerlens.example.in",
            "RESEND_API_KEY": "re_test_dummy_key_1234567890",
        }
    )


def _setup_user(
    db_path: Path,
    *,
    username: str = "otpuser",
    email: str = "OTPUser@Example.COM",
    role: str = "user",
    approval_status: str = "approved",
    is_active: bool = True,
):
    init_database(db_path)
    user = register_user(
        db_path,
        username=username,
        email=email,
        full_name="OTP Test User",
        password="InitialPassword123!",
        role=role,  # type: ignore[arg-type]
        allow_admin_creation=(role == "admin"),
        require_manual_approval=False,
    )
    if approval_status != "approved" or not is_active:
        with transaction(db_path) as conn:
            conn.execute(
                "UPDATE users SET approval_status = ?, is_active = ? WHERE id = ?;",
                (approval_status, 1 if is_active else 0, user.id),
            )
    return user


def test_otp_full_happy_path_hmac_storage_and_post_reset_invalidation(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OTP works end-to-end, stores only HMACs, keeps role/MFA, and invalidates prior resets."""
    settings = _otp_settings(tmp_path)
    db_path = settings.db_path
    user = _setup_user(db_path, username="mfaadmin", email="Admin@Example.in", role="admin")

    # Enable MFA to assert OTP reset never clears MFA posture
    totp_secret = generate_totp_secret()
    totp_now = compute_totp_code(totp_secret)
    enable_admin_mfa(db_path, actor=user, secret=totp_secret, verification_code=totp_now)

    # Also issue a legacy admin recovery token beforehand to confirm it gets invalidated after reset
    raw_admin_tok, _ = issue_password_reset_token(db_path, actor=user, target_user_id=user.id)

    sink = _CaptureEmailProvider()
    with caplog.at_level(logging.DEBUG):
        outcome = request_password_reset_otp(
            db_path,
            email="  admin@example.IN ",
            settings=settings,
            email_provider=sink,
        )

    assert outcome.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE
    assert outcome.delivery_status == "sent"
    assert len(sink.sent) == 1
    otp_code = str(sink.sent[0]["otp_code"])
    assert len(otp_code) == 6
    assert otp_code.isdigit()

    # Plaintext OTP must never appear in logs or database rows
    assert otp_code not in caplog.text
    conn = get_connection(db_path, read_only=True)
    try:
        rows = conn.execute(
            "SELECT token_hash, target_email_hash, used_at FROM password_reset_tokens;"
        ).fetchall()
        assert any("$" in str(r["token_hash"]) and otp_code not in str(r["token_hash"]) for r in rows)
        events = conn.execute("SELECT identifier_masked, reason FROM auth_events;").fetchall()
        for ev in events:
            assert otp_code not in str(ev["identifier_masked"])
            assert "admin@example.in" not in str(ev["identifier_masked"]).lower()
    finally:
        conn.close()

    # Reset without verification cannot bypass proof check
    with pytest.raises(AuthenticationError):
        complete_otp_password_reset(
            db_path,
            email="admin@example.in",
            reset_proof="forged-proof",
            new_password="NewStrongPassword123!",
            settings=settings,
        )

    reset_proof = verify_password_reset_otp(
        db_path,
        email="ADMIN@EXAMPLE.IN",
        otp_code=otp_code,
        settings=settings,
    )
    assert len(reset_proof) > 20

    # Weak password leaves proof unconsumed; stronger password then succeeds cleanly
    with pytest.raises(AuthValidationError):
        complete_otp_password_reset(
            db_path,
            email="admin@example.in",
            reset_proof=reset_proof,
            new_password="short",
            settings=settings,
        )

    complete_otp_password_reset(
        db_path,
        email="admin@example.in",
        reset_proof=reset_proof,
        new_password="BrandNewPassword987!",
        settings=settings,
    )

    # Old password fails; new password requires preserved MFA code; old reset token/proof unusable
    with pytest.raises(AuthenticationError):
        authenticate_user(db_path, identifier="mfaadmin", password="InitialPassword123!")

    with pytest.raises(AuthenticationError):
        complete_otp_password_reset(
            db_path,
            email="admin@example.in",
            reset_proof=reset_proof,
            new_password="ThirdPassword123!",
            settings=settings,
        )

    with pytest.raises(AuthenticationError):
        redeem_password_reset_token(
            db_path,
            identifier="mfaadmin",
            raw_token=raw_admin_tok,
            new_password="ThirdPassword123!",
        )

    signed_in = authenticate_user(
        db_path,
        identifier="mfaadmin",
        password="BrandNewPassword987!",
        required_portal="admin",
        totp_code=compute_totp_code(totp_secret),
    )
    assert signed_in.role == "admin"
    assert signed_in.mfa_enabled is True


def test_otp_expiry_max_attempts_and_anti_enumeration(tmp_path: Path) -> None:
    """Expired OTPs, >5 wrong attempts, and ineligible accounts all fail securely."""
    settings = _otp_settings(tmp_path)
    db_path = settings.db_path
    _setup_user(db_path, username="approved_u", email="approved@example.in")
    _setup_user(db_path, username="pending_u", email="pending@example.in", approval_status="pending")
    _setup_user(
        db_path, username="suspended_u", email="suspended@example.in", approval_status="suspended"
    )
    _setup_user(
        db_path, username="rejected_u", email="rejected@example.in", approval_status="rejected"
    )
    _setup_user(db_path, username="inactive_u", email="inactive@example.in", is_active=False)

    sink = _CaptureEmailProvider()
    for blocked_email in (
        "unknown@example.in",
        "pending@example.in",
        "suspended@example.in",
        "rejected@example.in",
        "inactive@example.in",
    ):
        res = request_password_reset_otp(
            db_path, email=blocked_email, settings=settings, email_provider=sink
        )
        assert res.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE
    assert sink.sent == []

    # Approved account receives code; test 5 wrong attempts invalidate challenge permanently
    res_ok = request_password_reset_otp(
        db_path, email="approved@example.in", settings=settings, email_provider=sink
    )
    assert res_ok.delivery_status == "sent"
    assert len(sink.sent) == 1
    real_otp = str(sink.sent[0]["otp_code"])
    wrong_otp = "000000" if real_otp != "000000" else "999999"

    for _ in range(5):
        with pytest.raises(AuthenticationError):
            verify_password_reset_otp(
                db_path,
                email="approved@example.in",
                otp_code=wrong_otp,
                settings=settings,
            )

    # Even the valid OTP is now rejected because 5 wrong attempts exhausted the challenge
    with pytest.raises(AuthenticationError):
        verify_password_reset_otp(
            db_path,
            email="approved@example.in",
            otp_code=real_otp,
            settings=settings,
        )

    # Backdate created_at beyond cooldown and simulate expired OTP on fresh challenge
    with transaction(db_path) as conn:
        old_ts = (datetime.now(UTC) - timedelta(minutes=10)).isoformat(timespec="seconds")
        conn.execute("UPDATE auth_events SET created_at = ?;", (old_ts,))

    res_exp = request_password_reset_otp(
        db_path, email="approved@example.in", settings=settings, email_provider=sink
    )
    assert res_exp.delivery_status == "sent"
    expired_otp = str(sink.sent[-1]["otp_code"])
    with transaction(db_path) as conn:
        past_iso = (datetime.now(UTC) - timedelta(seconds=5)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE password_reset_tokens SET expires_at = ? WHERE channel = 'email_otp' AND used_at IS NULL;",
            (past_iso,),
        )
    with pytest.raises(AuthenticationError):
        verify_password_reset_otp(
            db_path,
            email="approved@example.in",
            otp_code=expired_otp,
            settings=settings,
        )


def test_otp_cooldown_rate_limits_and_delivery_failure_invalidation(tmp_path: Path) -> None:
    """Enforces 60s cooldown, 5/hr per-email cap, 50/hr global cap, and mail-failure rollback."""
    settings = _otp_settings(tmp_path)
    db_path = settings.db_path
    _setup_user(db_path, username="ratelimit_u", email="limit@example.in")
    email_hmac = compute_email_hmac("limit@example.in", settings.require_otp_pepper_bytes())

    sink = _CaptureEmailProvider()
    first = request_password_reset_otp(
        db_path, email="limit@example.in", settings=settings, email_provider=sink
    )
    assert first.delivery_status == "sent"
    assert len(sink.sent) == 1

    # Immediate resend hits 60s cooldown -> suppressed neutrally
    second = request_password_reset_otp(
        db_path, email="limit@example.in", settings=settings, email_provider=sink
    )
    assert second.delivery_status == "suppressed"
    assert second.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE
    assert len(sink.sent) == 1

    # Delivery failure invalidates newly created challenge atomically
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE auth_events SET created_at = ?;",
            ((datetime.now(UTC) - timedelta(minutes=2)).isoformat(timespec="seconds"),),
        )
    failing_sink: EmailDeliveryProvider = _CaptureEmailProvider(should_fail=True)
    failed_out = request_password_reset_otp(
        db_path, email="limit@example.in", settings=settings, email_provider=failing_sink
    )
    assert failed_out.delivery_status == "delivery_failed"
    assert failed_out.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE
    conn = get_connection(db_path, read_only=True)
    try:
        unclosed = conn.execute(
            "SELECT COUNT(*) FROM password_reset_tokens "
            "WHERE target_email_hash = ? AND channel = 'email_otp' AND used_at IS NULL;",
            (email_hmac,),
        ).fetchone()[0]
        assert int(unclosed) == 0
    finally:
        conn.close()

    # Seed 5 recent requests for limit@example.in -> per-email 5/hr limit suppresses
    with transaction(db_path) as conn:
        two_mins_ago = (datetime.now(UTC) - timedelta(minutes=2)).isoformat(timespec="seconds")
        for _ in range(5):
            conn.execute(
                "INSERT INTO auth_events (user_id, identifier_masked, portal, event_type, status, reason, created_at) "
                "VALUES (NULL, ?, 'user', 'password_reset_otp_sent', 'success', '', ?);",
                (email_hmac, two_mins_ago),
            )
    capped = request_password_reset_otp(
        db_path, email="limit@example.in", settings=settings, email_provider=sink
    )
    assert capped.delivery_status == "suppressed"

    # Global 50/hr limit suppresses even a brand-new eligible email (counts issued OTPs only)
    _setup_user(db_path, username="global_u", email="other@example.in")
    with transaction(db_path) as conn:
        now_iso = datetime.now(UTC).isoformat(timespec="seconds")
        for idx in range(50):
            conn.execute(
                "INSERT INTO auth_events "
                "(user_id, identifier_masked, portal, event_type, status, reason, created_at) "
                "VALUES (NULL, ?, 'user', 'password_reset_otp_sent', 'success', '', ?);",
                (f"other_hmac_{idx}", now_iso),
            )
    globally_capped = request_password_reset_otp(
        db_path, email="other@example.in", settings=settings, email_provider=sink
    )
    assert globally_capped.delivery_status == "suppressed"
    assert globally_capped.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE


def test_otp_concurrent_verification_and_dispatch_ui_flow(tmp_path: Path) -> None:
    """Concurrent verification honors max attempts cleanly; 3-step auth dispatcher works."""
    settings = _otp_settings(tmp_path)
    db_path = settings.db_path
    _setup_user(db_path, username="race_u", email="race@example.in")
    sink = _CaptureEmailProvider()

    # Run concurrent verifications against an active challenge to test SQLite locking & attempt limits
    request_password_reset_otp(
        db_path, email="race@example.in", settings=settings, email_provider=sink
    )
    otp_code = str(sink.sent[0]["otp_code"])
    wrong_code = "123456" if otp_code != "123456" else "654321"

    def _try_wrong(_: int) -> str:
        try:
            verify_password_reset_otp(
                db_path, email="race@example.in", otp_code=wrong_code, settings=settings
            )
            return "unexpected_ok"
        except AuthenticationError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_try_wrong, range(8)))
    assert all(out == "rejected" for out in outcomes)

    # Clear cooldown and exercise 3-step dispatch_auth_submission flow cleanly
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE auth_events SET created_at = ?;",
            ((datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds"),),
        )

    session_state: dict[str, object] = {}
    res_step1 = dispatch_auth_submission(
        db_path,
        {"action": "recover_request_otp", "email": "race@example.in"},
        session=session_state,
        settings=settings,
        email_provider=sink,
    )
    assert res_step1.mode == "recover"
    assert session_state["cl_otp_reset_step"] == "verify"
    otp_step2 = str(sink.sent[-1]["otp_code"])

    res_step2 = dispatch_auth_submission(
        db_path,
        {"action": "recover_verify_otp", "otp_code": otp_step2},
        session=session_state,
        settings=settings,
    )
    assert res_step2.status_kind == "success"
    assert session_state["cl_otp_reset_step"] == "reset"

    res_step3 = dispatch_auth_submission(
        db_path,
        {
            "action": "recover_complete_otp",
            "new_password": "UiResetPassword123!",
            "confirm_password": "UiResetPassword123!",
        },
        session=session_state,
        settings=settings,
    )
    assert res_step3.mode == "login"
    assert res_step3.status_kind == "success"
    assert "cl_otp_reset_proof" not in session_state

    # Admin disabling recovery blocks UI dispatcher immediately
    admin_actor = _setup_user(
        db_path, username="sys_admin_otp", email="sysadmin_otp@example.in", role="admin"
    )
    update_system_setting(
        db_path,
        actor=admin_actor,
        setting_key="password_recovery_enabled",
        setting_value="0",
    )
    res_disabled = dispatch_auth_submission(
        db_path,
        {"action": "recover_request_otp", "email": "race@example.in"},
        session=session_state,
        settings=settings,
        email_provider=sink,
    )
    assert res_disabled.status_kind == "error"
    assert "disabled" in res_disabled.status_message.lower()


def test_otp_replay_proof_lockout_expiry_and_concurrent_single_verify(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OTP verifies once, wrong proofs lock out atomically, and concurrent verify wins once."""
    settings = _otp_settings(tmp_path)
    db_path = settings.db_path
    _setup_user(db_path, username="replay_u", email="replay@example.in")
    email_hmac = compute_email_hmac("replay@example.in", settings.require_otp_pepper_bytes())
    sink = _CaptureEmailProvider()

    # 1. Single-use OTP: concurrent verification with the SAME valid OTP succeeds exactly once
    request_password_reset_otp(
        db_path, email="replay@example.in", settings=settings, email_provider=sink
    )
    valid_otp = str(sink.sent[-1]["otp_code"])

    def _try_valid(_: int) -> str | None:
        try:
            return verify_password_reset_otp(
                db_path, email="replay@example.in", otp_code=valid_otp, settings=settings
            )
        except AuthenticationError:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        proofs = list(pool.map(_try_valid, range(6)))

    winning_proofs = [p for p in proofs if p is not None]
    assert len(winning_proofs) == 1
    winning_proof = winning_proofs[0]

    # Sequential replay of the same OTP is still blocked and logged as a failure
    with pytest.raises(AuthenticationError):
        verify_password_reset_otp(
            db_path, email="replay@example.in", otp_code=valid_otp, settings=settings
        )

    # 2. Repeated wrong reset-proof attempts count atomically and lock out after 5 failures
    with caplog.at_level(logging.DEBUG):
        for attempt_idx in range(5):
            with pytest.raises(AuthenticationError):
                complete_otp_password_reset(
                    db_path,
                    email="replay@example.in",
                    reset_proof=f"bad_proof_secret_{attempt_idx}",
                    new_password="NewValidPassword123!",
                    settings=settings,
                )
            assert f"bad_proof_secret_{attempt_idx}" not in caplog.text

    assert valid_otp not in caplog.text
    assert winning_proof not in caplog.text

    # Even the previously valid proof is now locked out and unusable
    with pytest.raises(AuthenticationError):
        complete_otp_password_reset(
            db_path,
            email="replay@example.in",
            reset_proof=winning_proof,
            new_password="NewValidPassword123!",
            settings=settings,
        )

    conn = get_connection(db_path, read_only=True)
    try:
        tok = conn.execute(
            "SELECT attempt_count, used_at, reset_proof_hash FROM password_reset_tokens "
            "WHERE target_email_hash = ? ORDER BY id DESC LIMIT 1;",
            (email_hmac,),
        ).fetchone()
        assert tok is not None
        assert int(tok["attempt_count"]) == 5
        assert tok["used_at"] is not None
        assert tok["reset_proof_hash"] is None

        reasons = [
            str(r["reason"])
            for r in conn.execute(
                "SELECT reason FROM auth_events WHERE event_type = 'password_reset_failed';"
            ).fetchall()
        ]
        assert "invalid_proof" in reasons
        assert "proof_max_attempts_exceeded" in reasons
    finally:
        conn.close()

    # 3. Verified OTP whose TTL expires before step 3 cannot complete and gets closed cleanly
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE auth_events SET created_at = ?;",
            ((datetime.now(UTC) - timedelta(hours=2)).isoformat(timespec="seconds"),),
        )
    request_password_reset_otp(
        db_path, email="replay@example.in", settings=settings, email_provider=sink
    )
    otp_exp = str(sink.sent[-1]["otp_code"])
    proof_exp = verify_password_reset_otp(
        db_path, email="replay@example.in", otp_code=otp_exp, settings=settings
    )
    with transaction(db_path) as conn:
        past_iso = (datetime.now(UTC) - timedelta(seconds=5)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE password_reset_tokens SET expires_at = ? "
            "WHERE target_email_hash = ? AND used_at IS NULL;",
            (past_iso, email_hmac),
        )
    with pytest.raises(AuthenticationError):
        complete_otp_password_reset(
            db_path,
            email="replay@example.in",
            reset_proof=proof_exp,
            new_password="ExpiredTestPassword123!",
            settings=settings,
        )
    conn = get_connection(db_path, read_only=True)
    try:
        closed = conn.execute(
            "SELECT used_at, reset_proof_hash FROM password_reset_tokens "
            "WHERE target_email_hash = ? ORDER BY id DESC LIMIT 1;",
            (email_hmac,),
        ).fetchone()
        assert closed is not None
        assert closed["used_at"] is not None
        assert closed["reset_proof_hash"] is None
    finally:
        conn.close()


def test_otp_unknown_email_flood_does_not_exhaust_global_quota_or_race(tmp_path: Path) -> None:
    """Unknown-email floods and concurrency preserve global OTP capacity & neutral replies."""
    settings = _otp_settings(tmp_path)
    db_path = settings.db_path
    _setup_user(db_path, username="valid_quota_u", email="valid.quota@example.in")
    sink = _CaptureEmailProvider()

    # 60 distinct unknown-email probes (exceeding 50/hr global limit if miscounted)
    unknown_emails = [f"unknown_probe_{i}@example.in" for i in range(60)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        probe_outcomes = list(
            pool.map(
                lambda em: request_password_reset_otp(
                    db_path, email=em, settings=settings, email_provider=sink
                ),
                unknown_emails,
            )
        )
    assert all(out.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE for out in probe_outcomes)
    assert all(out.delivery_status == "suppressed" for out in probe_outcomes)
    assert sink.sent == []

    # Per-email cooldown applies even to repeated unknown email probes
    repeat_unknown = request_password_reset_otp(
        db_path, email="unknown_probe_0@example.in", settings=settings, email_provider=sink
    )
    assert repeat_unknown.delivery_status == "suppressed"
    assert repeat_unknown.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE

    # No OTP tokens were created for nonexistent accounts
    conn = get_connection(db_path, read_only=True)
    try:
        tok_cnt = conn.execute("SELECT COUNT(*) FROM password_reset_tokens;").fetchone()[0]
        assert int(tok_cnt) == 0
    finally:
        conn.close()

    # Legitimate active user MUST still receive an OTP cleanly after 60 unknown probes
    # Concurrent requests for the same valid account must only send ONE OTP (cooldown lock)
    with ThreadPoolExecutor(max_workers=6) as pool:
        valid_outcomes = list(
            pool.map(
                lambda _i: request_password_reset_otp(
                    db_path,
                    email="valid.quota@example.in",
                    settings=settings,
                    email_provider=sink,
                ),
                range(6),
            )
        )
    assert all(out.neutral_message == OTP_REQUEST_NEUTRAL_MESSAGE for out in valid_outcomes)
    sent_count = sum(1 for out in valid_outcomes if out.delivery_status == "sent")
    assert sent_count == 1
    assert len(sink.sent) == 1


def test_otp_ui_cooldown_persistence_does_not_store_sensitive_data() -> None:
    """Client OTP resend cooldown uses neutral sessionStorage timestamp without storing emails/OTPs."""
    root = Path(__file__).resolve().parents[2]
    app_js = (root / "src" / "careerlens" / "ui" / "auth_component" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "cl_otp_resend_until_ms" in app_js
    assert "readPersistedCooldownSeconds" in app_js
    assert "writePersistedCooldownSeconds" in app_js
    assert "localStorage" not in app_js
    assert "sessionStorage.setItem(OTP_COOLDOWN_STORAGE_KEY, String(nextUntil))" in app_js
