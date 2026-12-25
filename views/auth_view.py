"""Unified Animated Split-Screen Auth, Registration, Password Recovery & Account Security."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.config import AppSettings, load_settings
from careerlens.constants import (
    MIN_PASSWORD_LENGTH,
    PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS,
)
from careerlens.db.admin_ops import get_system_settings_map
from careerlens.db.connection import DbTarget, is_db_unavailable_error
from careerlens.security.auth import (
    AccountLockedError,
    AccountRejectedError,
    AccountSuspendedError,
    AuthenticatedUser,
    AuthenticationError,
    AuthorizationError,
    AuthValidationError,
    DuplicateUserError,
    EmailDeliveryError,
    InvalidMfaCodeError,
    MfaRequiredError,
    PendingApprovalError,
    PortalMismatchError,
    authenticate_user,
    change_password,
    complete_otp_password_reset,
    count_registered_users,
    redeem_password_reset_token,
    register_user,
    request_password_reset_otp,
    verify_password_reset_otp,
)
from careerlens.security.email_provider import EmailDeliveryProvider
from careerlens.security.logging_utils import redact_sensitive_text
from careerlens.ui.components import esc, render_hero
from careerlens.ui.runtime import (
    DB_ERROR_SESSION_KEY,
    consume_flash_message,
    format_db_unavailable_message,
    get_current_user,
    get_db_target,
    get_runtime_settings,
    require_page_access,
    set_flash_message,
    sign_in_session,
)

_AUTH_MODE_KEY = "cl_auth_view_mode"
_AUTH_STATUS_KEY = "cl_auth_status"
_MFA_CHALLENGE_KEY = "cl_mfa_challenge_id"
_LAST_NONCE_KEY = "_cl_auth_last_nonce"
_OTP_STEP_KEY = "cl_otp_reset_step"
_OTP_EMAIL_KEY = "cl_otp_reset_email"
_OTP_PROOF_KEY = "cl_otp_reset_proof"
_OTP_SENT_AT_KEY = "cl_otp_reset_sent_at"
_OTP_MODE_KEY = "cl_otp_reset_mode"


def _clear_otp_recovery_state(state: Any) -> None:
    """Clear all transient email-OTP password recovery keys from session state."""
    for key in (
        _OTP_STEP_KEY,
        _OTP_EMAIL_KEY,
        _OTP_PROOF_KEY,
        _OTP_SENT_AT_KEY,
        _OTP_MODE_KEY,
    ):
        state.pop(key, None)


def _remaining_resend_cooldown(state: Any) -> int:
    raw_ts = state.get(_OTP_SENT_AT_KEY)
    if not isinstance(raw_ts, (int, float)):
        return 0
    elapsed = int(max(0.0, time.time() - float(raw_ts)))
    return max(0, PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS - elapsed)

_COMPONENT_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "auth_component"
)
_careerlens_auth_component = components.declare_component(
    "careerlens_auth",
    path=str(_COMPONENT_DIR),
)


@dataclass(frozen=True, slots=True)
class AuthDispatchResult:
    """Deterministic outcome of handling a login, registration, or recovery submission."""

    mode: str
    authenticated: bool = False
    user: AuthenticatedUser | None = None
    status_kind: str = ""
    status_message: str = ""
    mfa_required: bool = False
    should_rerun: bool = False


def dispatch_auth_submission(
    db_path: DbTarget,
    payload: dict[str, Any],
    *,
    session: Any | None = None,
    settings: AppSettings | None = None,
    email_provider: EmailDeliveryProvider | None = None,
) -> AuthDispatchResult:
    """Validate and process one interactive auth payload securely across SQLite or Postgres."""
    state = st.session_state if session is None else session
    resolved_settings = settings or (
        db_path if isinstance(db_path, AppSettings) else load_settings()
    )
    try:
        return _dispatch_auth_submission_inner(
            db_path,
            payload,
            state=state,
            resolved_settings=resolved_settings,
            session=session,
            email_provider=email_provider,
        )
    except Exception as exc:
        if not is_db_unavailable_error(exc):
            raise
        safe_err = redact_sensitive_text(str(exc), extra_secrets=resolved_settings.secret_values())
        logging.getLogger(__name__).warning(
            "Auth submission failed because database is unavailable (%s): %s",
            type(exc).__name__,
            safe_err[:300],
        )
        cur_mode = str(state.get(_AUTH_MODE_KEY) or "login")
        if cur_mode not in {"login", "register", "recover"}:
            cur_mode = "login"
        msg = format_db_unavailable_message(resolved_settings, exc)
        state[DB_ERROR_SESSION_KEY] = msg
        res = AuthDispatchResult(
            mode=cur_mode,
            status_kind="error",
            status_message=msg,
            mfa_required=bool(state.get(_MFA_CHALLENGE_KEY)),
            should_rerun=True,
        )
        state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
        return res


def _dispatch_auth_submission_inner(
    db_path: DbTarget,
    payload: dict[str, Any],
    *,
    state: Any,
    resolved_settings: AppSettings,
    session: Any | None = None,
    email_provider: EmailDeliveryProvider | None = None,
) -> AuthDispatchResult:
    """Execute validated auth submission against SQLite or PostgreSQL."""
    action = str(payload.get("action") or "").strip().lower()

    if action == "mode":
        next_mode = str(payload.get("mode") or "login").strip().lower()
        if next_mode not in {"login", "register", "recover"}:
            next_mode = "login"
        state[_AUTH_MODE_KEY] = next_mode
        state.pop(_AUTH_STATUS_KEY, None)
        if next_mode != "login":
            state.pop(_MFA_CHALLENGE_KEY, None)
        if next_mode != "recover":
            _clear_otp_recovery_state(state)
        return AuthDispatchResult(mode=next_mode, should_rerun=False)

    if action == "login":
        identifier = str(payload.get("identifier") or "").strip()
        password = str(payload.get("password") or "")
        totp_code = str(payload.get("totp_code") or "").strip()
        if not identifier or not password:
            res = AuthDispatchResult(
                mode="login",
                status_kind="error",
                status_message="Please enter both your username/email and password.",
                mfa_required=bool(state.get(_MFA_CHALLENGE_KEY)),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        try:
            user = authenticate_user(
                db_path,
                identifier=identifier,
                password=password,
                required_portal="any",
                totp_code=totp_code or None,
            )
        except MfaRequiredError as exc:
            state[_MFA_CHALLENGE_KEY] = identifier
            res = AuthDispatchResult(
                mode="login",
                status_kind="warning",
                status_message=str(exc),
                mfa_required=True,
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res
        except PendingApprovalError as exc:
            state.pop(_MFA_CHALLENGE_KEY, None)
            res = AuthDispatchResult(
                mode="login",
                status_kind="warning",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res
        except (
            AccountRejectedError,
            AccountSuspendedError,
            InvalidMfaCodeError,
            AccountLockedError,
            PortalMismatchError,
            AuthenticationError,
        ) as exc:
            msg = str(exc)
            if (
                type(exc) is AuthenticationError
                and "Invalid credentials." in msg
                and count_registered_users(db_path) == 0
            ):
                if resolved_settings.has_postgres_config:
                    msg = (
                        "Invalid credentials. No user accounts exist in this deployment's "
                        "PostgreSQL database yet—create an account to continue."
                    )
                else:
                    msg = (
                        "Invalid credentials. No user accounts exist in this deployment's "
                        "database yet (ephemeral Cloud storage resets after updates or restarts)—"
                        "create an account to continue, or restore a verified backup."
                    )
            res = AuthDispatchResult(
                mode="login",
                status_kind="error",
                status_message=msg,
                mfa_required=bool(state.get(_MFA_CHALLENGE_KEY)),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        target_portal = "admin" if user.role == "admin" else "user"
        state.pop(_AUTH_STATUS_KEY, None)
        state.pop(_MFA_CHALLENGE_KEY, None)
        state.pop(_AUTH_MODE_KEY, None)
        state["_cl_post_login_reveal"] = True
        if session is None:
            sign_in_session(user, portal=target_portal)
            welcome_msg = (
                f"Administrator session verified for {user.full_name}."
                if target_portal == "admin"
                else f"Welcome back, {user.full_name}."
            )
            set_flash_message(welcome_msg)
        return AuthDispatchResult(
            mode="login",
            authenticated=True,
            user=user,
            status_kind="success",
            should_rerun=True,
        )

    if action == "register":
        full_name = str(payload.get("full_name") or "").strip()
        username = str(payload.get("username") or "").strip()
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        confirm_password = str(payload.get("confirm_password") or "")
        terms_ok = bool(payload.get("terms_accepted"))

        state[_AUTH_MODE_KEY] = "register"
        if not terms_ok:
            res = AuthDispatchResult(
                mode="register",
                status_kind="error",
                status_message=(
                    "Please acknowledge the Terms of Use and Privacy Policy to continue."
                ),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res
        if password != confirm_password:
            res = AuthDispatchResult(
                mode="register",
                status_kind="error",
                status_message="Password and confirmation do not match.",
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        try:
            new_user = register_user(
                db_path,
                username=username,
                email=email,
                full_name=full_name,
                password=password,
                role="user",
            )
        except (AuthValidationError, DuplicateUserError, AuthorizationError) as exc:
            res = AuthDispatchResult(
                mode="register",
                status_kind="error",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        if new_user.approval_status == "pending":
            state[_AUTH_MODE_KEY] = "login"
            res = AuthDispatchResult(
                mode="login",
                status_kind="warning",
                status_message=(
                    f"Registration submitted for {new_user.full_name} (@{new_user.username}). "
                    "Account status: Pending Administrator Approval."
                ),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        state.pop(_AUTH_STATUS_KEY, None)
        state.pop(_AUTH_MODE_KEY, None)
        state["_cl_post_login_reveal"] = True
        if session is None:
            sign_in_session(new_user, portal="user")
            set_flash_message(f"Welcome back, {new_user.full_name}. Your workspace is ready.")
        return AuthDispatchResult(
            mode="register",
            authenticated=True,
            user=new_user,
            status_kind="success",
            should_rerun=True,
        )

    if action in {
        "recover",
        "recover_request_otp",
        "recover_verify_otp",
        "recover_complete_otp",
        "recover_change_email",
        "recover_mode",
    }:
        sys_cfg = get_system_settings_map(db_path)
        if sys_cfg.get("password_recovery_enabled", "1") == "0":
            state[_AUTH_MODE_KEY] = "recover"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message="Password recovery is currently disabled by an administrator.",
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

    if action == "recover_mode":
        req_mode = str(payload.get("recover_mode") or "otp").strip().lower()
        state[_AUTH_MODE_KEY] = "recover"
        state[_OTP_MODE_KEY] = "token" if req_mode == "token" else "otp"
        state.pop(_AUTH_STATUS_KEY, None)
        return AuthDispatchResult(mode="recover", should_rerun=False)

    if action == "recover_change_email":
        state[_AUTH_MODE_KEY] = "recover"
        state[_OTP_MODE_KEY] = "otp"
        state[_OTP_STEP_KEY] = "email"
        state.pop(_OTP_PROOF_KEY, None)
        state.pop(_AUTH_STATUS_KEY, None)
        return AuthDispatchResult(mode="recover", should_rerun=True)

    if action == "recover_request_otp":
        email = str(payload.get("email") or state.get(_OTP_EMAIL_KEY) or "").strip()
        is_resend = bool(payload.get("is_resend"))
        state[_AUTH_MODE_KEY] = "recover"
        state[_OTP_MODE_KEY] = "otp"
        try:
            outcome = request_password_reset_otp(
                db_path,
                email=email,
                settings=resolved_settings,
                email_provider=email_provider,
            )
        except (AuthValidationError, EmailDeliveryError) as exc:
            if not is_resend:
                state[_OTP_STEP_KEY] = "email"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        state[_OTP_EMAIL_KEY] = email.strip().lower()
        state[_OTP_STEP_KEY] = "verify"
        state.pop(_OTP_PROOF_KEY, None)
        state[_OTP_SENT_AT_KEY] = time.time()
        res = AuthDispatchResult(
            mode="recover",
            status_kind="info",
            status_message=outcome.neutral_message,
            should_rerun=True,
        )
        state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
        return res

    if action == "recover_verify_otp":
        email = str(state.get(_OTP_EMAIL_KEY) or payload.get("email") or "").strip().lower()
        otp_code = str(payload.get("otp_code") or "").strip()
        state[_AUTH_MODE_KEY] = "recover"
        state[_OTP_MODE_KEY] = "otp"
        if not email:
            state[_OTP_STEP_KEY] = "email"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message="Enter your registered email address first.",
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res
        try:
            reset_proof = verify_password_reset_otp(
                db_path,
                email=email,
                otp_code=otp_code,
                settings=resolved_settings,
            )
        except AuthenticationError as exc:
            state[_OTP_STEP_KEY] = "verify"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        state[_OTP_PROOF_KEY] = reset_proof
        state[_OTP_STEP_KEY] = "reset"
        res = AuthDispatchResult(
            mode="recover",
            status_kind="success",
            status_message="Verification code confirmed. Enter your new password.",
            should_rerun=True,
        )
        state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
        return res

    if action == "recover_complete_otp":
        email = str(state.get(_OTP_EMAIL_KEY) or "").strip().lower()
        reset_proof = str(state.get(_OTP_PROOF_KEY) or "").strip()
        new_pw = str(payload.get("new_password") or "")
        confirm_pw = str(payload.get("confirm_password") or "")
        state[_AUTH_MODE_KEY] = "recover"
        state[_OTP_MODE_KEY] = "otp"

        if not email or not reset_proof:
            _clear_otp_recovery_state(state)
            state[_OTP_STEP_KEY] = "email"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message="Your password reset verification expired. Please request a new code.",
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        if new_pw != confirm_pw:
            state[_OTP_STEP_KEY] = "reset"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message="New password and confirmation do not match.",
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        try:
            complete_otp_password_reset(
                db_path,
                email=email,
                reset_proof=reset_proof,
                new_password=new_pw,
                settings=resolved_settings,
            )
        except AuthValidationError as exc:
            state[_OTP_STEP_KEY] = "reset"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res
        except AuthenticationError as exc:
            _clear_otp_recovery_state(state)
            state[_OTP_STEP_KEY] = "email"
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        _clear_otp_recovery_state(state)
        state[_AUTH_MODE_KEY] = "login"
        res = AuthDispatchResult(
            mode="login",
            status_kind="success",
            status_message="Password reset cleanly. Sign in with your new password.",
            should_rerun=True,
        )
        state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
        return res

    if action == "recover":
        identifier = str(payload.get("identifier") or "").strip()
        token = str(payload.get("token") or "").strip()
        new_pw = str(payload.get("new_password") or "")
        confirm_pw = str(payload.get("confirm_password") or "")
        state[_AUTH_MODE_KEY] = "recover"
        state[_OTP_MODE_KEY] = "token"

        if new_pw != confirm_pw:
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message="New password and confirmation do not match.",
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res
        try:
            redeem_password_reset_token(
                db_path,
                identifier=identifier,
                raw_token=token,
                new_password=new_pw,
            )
        except (AuthValidationError, AuthenticationError) as exc:
            res = AuthDispatchResult(
                mode="recover",
                status_kind="error",
                status_message=str(exc),
                should_rerun=True,
            )
            state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
            return res

        _clear_otp_recovery_state(state)
        state[_AUTH_MODE_KEY] = "login"
        res = AuthDispatchResult(
            mode="login",
            status_kind="success",
            status_message="Password reset cleanly. Sign in with your new password.",
            should_rerun=True,
        )
        state[_AUTH_STATUS_KEY] = (res.status_kind, res.status_message)
        return res

    return AuthDispatchResult(mode=str(state.get(_AUTH_MODE_KEY) or "login"))


def render_auth_page() -> None:
    """Render full-viewport unified split-screen CareerLens AI authentication experience."""
    pre_existing_db_error = str(st.session_state.get(DB_ERROR_SESSION_KEY) or "").strip()
    settings = get_runtime_settings(clear_db_error=not pre_existing_db_error)
    db_target = get_db_target(settings)

    db_error = (
        str(st.session_state.get(DB_ERROR_SESSION_KEY) or "").strip() or pre_existing_db_error
    )
    existing_user = None
    if not db_error:
        try:
            existing_user = get_current_user(db_target)
        except Exception as exc:
            if not is_db_unavailable_error(exc):
                raise
            db_error = format_db_unavailable_message(settings, exc)
            st.session_state[DB_ERROR_SESSION_KEY] = db_error
    if existing_user is not None:
        st.success(f"Signed in as {existing_user.full_name} (@{existing_user.username}).")
        return

    flash = consume_flash_message()
    if flash:
        st.session_state[_AUTH_STATUS_KEY] = ("info", flash)

    qp_mode = str(st.query_params.get("mode") or "").strip().lower()
    if qp_mode in {"login", "register", "recover"} and _AUTH_MODE_KEY not in st.session_state:
        st.session_state[_AUTH_MODE_KEY] = qp_mode

    mode = str(st.session_state.get(_AUTH_MODE_KEY) or "login")
    if mode not in {"login", "register", "recover"}:
        mode = "login"

    status_pair = st.session_state.get(_AUTH_STATUS_KEY)
    if isinstance(status_pair, tuple) and len(status_pair) == 2:
        status_kind, status_message = str(status_pair[0]), str(status_pair[1])
    else:
        status_kind, status_message = "", ""

    sys_cfg: dict[str, str] = {}
    if not db_error:
        try:
            sys_cfg = get_system_settings_map(db_target)
        except Exception as exc:
            if not is_db_unavailable_error(exc):
                raise
            db_error = format_db_unavailable_message(settings, exc)
            st.session_state[DB_ERROR_SESSION_KEY] = db_error

    if db_error:
        status_kind, status_message = "error", db_error
    elif not status_message and mode == "login":
        user_count = count_registered_users(db_target)
        if user_count == 0:
            status_kind = "info"
            status_message = (
                "No user accounts exist in this deployment's database yet. "
                "Click 'Create account' below to register your first account."
            )
        elif user_count < 0:
            status_kind = "error"
            status_message = (
                "Database connection is temporarily unavailable. "
                "Please verify database settings and retry in a moment."
            )
    recover_step = str(st.session_state.get(_OTP_STEP_KEY) or "email")
    if recover_step not in {"email", "verify", "reset"}:
        recover_step = "email"
    recover_mode = str(st.session_state.get(_OTP_MODE_KEY) or "otp")
    if recover_mode not in {"otp", "token"}:
        recover_mode = "otp"

    payload = _careerlens_auth_component(
        mode=mode,
        status_kind=status_kind,
        status_message=status_message,
        mfa_required=bool(st.session_state.get(_MFA_CHALLENGE_KEY)),
        manual_approval=sys_cfg.get("require_manual_user_approval") == "1",
        recovery_enabled=sys_cfg.get("password_recovery_enabled", "1") != "0",
        recover_mode=recover_mode,
        recover_step=recover_step,
        recover_email=str(st.session_state.get(_OTP_EMAIL_KEY) or ""),
        recover_cooldown_seconds=_remaining_resend_cooldown(st.session_state),
        response_nonce=str(st.session_state.get(_LAST_NONCE_KEY) or ""),
        key="cl_auth_component",
        default=None,
    )

    if isinstance(payload, dict):
        nonce = str(payload.get("nonce") or "")
        if nonce and nonce != st.session_state.get(_LAST_NONCE_KEY):
            st.session_state[_LAST_NONCE_KEY] = nonce
            outcome = dispatch_auth_submission(db_target, payload, settings=settings)
            if outcome.should_rerun:
                st.rerun()


def render_account_page(*, show_hero: bool = True) -> None:
    """Render authenticated Account Profile, Approval Status & Password Change view."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:account",
    )
    if user is None:
        return

    if show_hero:
        render_hero(
            title="Account & Security Settings",
            subtitle=(
                "Review your verified portal identity, approval status, MFA posture, and update "
                "your Argon2id password safely."
            ),
            badge_text=f"Role: {user.role.upper()} · Status: {user.approval_status.upper()}",
        )

    last_login = user.last_login_at or "Current session"
    mfa_text = "Enabled (TOTP)" if user.mfa_enabled else "Not enabled"
    st.markdown(
        '<div class="cl-card">'
        '<div class="cl-card-header">'
        f'<h3 class="cl-card-title">{esc(user.full_name)}</h3>'
        f'<span class="cl-badge cl-badge-cyan">@{esc(user.username)}</span>'
        "</div>"
        f'<div class="cl-subscore-row">'
        f"<span><strong>Email:</strong> {esc(user.email)}</span>"
        f"<span><strong>Role:</strong> {esc(user.role)}</span>"
        f"<span><strong>Approval:</strong> {esc(user.approval_status.title())}</span>"
        f"<span><strong>MFA:</strong> {esc(mfa_text)}</span>"
        f"<span><strong>Last Login:</strong> {esc(last_login)}</span>"
        "</div>"
        "</div>",
        unsafe_allow_html=True,
    )

    with st.form("cl_change_password_form", clear_on_submit=True):
        st.subheader("Change Password")
        current_pw = st.text_input("Current Password", type="password", key="cl_cp_current")
        new_pw = st.text_input(
            "New Password",
            type="password",
            key="cl_cp_new",
            help=(
                f"Minimum {MIN_PASSWORD_LENGTH} characters including uppercase, lowercase, "
                "and numeric characters."
            ),
        )
        confirm_pw = st.text_input("Confirm New Password", type="password", key="cl_cp_confirm")
        cp_submitted = st.form_submit_button("Update Password", type="primary")

    if cp_submitted:
        if new_pw != confirm_pw:
            st.error("New password and confirmation do not match.")
        else:
            try:
                change_password(
                    db_target,
                    user_id=user.id,
                    current_password=current_pw,
                    new_password=new_pw,
                )
            except (AuthValidationError, AuthenticationError) as exc:
                st.error(str(exc))
            else:
                st.success("Password updated successfully using Argon2id.")
