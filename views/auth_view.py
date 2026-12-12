"""Unified Animated Split-Screen Auth, Registration, Password Recovery & Account Security."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.constants import MIN_PASSWORD_LENGTH
from careerlens.db.admin_ops import get_system_settings_map
from careerlens.security.auth import (
    AccountLockedError,
    AccountRejectedError,
    AccountSuspendedError,
    AuthenticatedUser,
    AuthenticationError,
    AuthorizationError,
    AuthValidationError,
    DuplicateUserError,
    InvalidMfaCodeError,
    MfaRequiredError,
    PendingApprovalError,
    PortalMismatchError,
    authenticate_user,
    change_password,
    count_registered_users,
    redeem_password_reset_token,
    register_user,
)
from careerlens.ui.components import esc, render_hero
from careerlens.ui.runtime import (
    consume_flash_message,
    get_current_user,
    get_runtime_settings,
    require_page_access,
    set_flash_message,
    sign_in_session,
)

_AUTH_MODE_KEY = "cl_auth_view_mode"
_AUTH_STATUS_KEY = "cl_auth_status"
_MFA_CHALLENGE_KEY = "cl_mfa_challenge_id"
_LAST_NONCE_KEY = "_cl_auth_last_nonce"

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
    db_path: Path,
    payload: dict[str, Any],
    *,
    session: Any | None = None,
) -> AuthDispatchResult:
    """Validate and process one interactive auth payload securely via SQLite backend."""
    state = st.session_state if session is None else session
    action = str(payload.get("action") or "").strip().lower()

    if action == "mode":
        next_mode = str(payload.get("mode") or "login").strip().lower()
        if next_mode not in {"login", "register", "recover"}:
            next_mode = "login"
        state[_AUTH_MODE_KEY] = next_mode
        state.pop(_AUTH_STATUS_KEY, None)
        if next_mode != "login":
            state.pop(_MFA_CHALLENGE_KEY, None)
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

    if action == "recover":
        identifier = str(payload.get("identifier") or "").strip()
        token = str(payload.get("token") or "").strip()
        new_pw = str(payload.get("new_password") or "")
        confirm_pw = str(payload.get("confirm_password") or "")
        state[_AUTH_MODE_KEY] = "recover"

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
    settings = get_runtime_settings()

    existing_user = get_current_user(settings.db_path)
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

    sys_cfg = get_system_settings_map(settings.db_path)
    payload = _careerlens_auth_component(
        mode=mode,
        status_kind=status_kind,
        status_message=status_message,
        mfa_required=bool(st.session_state.get(_MFA_CHALLENGE_KEY)),
        manual_approval=sys_cfg.get("require_manual_user_approval") == "1",
        response_nonce=str(st.session_state.get(_LAST_NONCE_KEY) or ""),
        key="cl_auth_component",
        default=None,
    )

    if isinstance(payload, dict):
        nonce = str(payload.get("nonce") or "")
        if nonce and nonce != st.session_state.get(_LAST_NONCE_KEY):
            st.session_state[_LAST_NONCE_KEY] = nonce
            outcome = dispatch_auth_submission(settings.db_path, payload)
            if outcome.should_rerun:
                st.rerun()


def render_account_page(*, show_hero: bool = True) -> None:
    """Render authenticated Account Profile, Approval Status & Password Change view."""
    settings = get_runtime_settings()
    user = require_page_access(
        settings.db_path,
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
                    settings.db_path,
                    user_id=user.id,
                    current_password=current_pw,
                    new_password=new_pw,
                )
            except (AuthValidationError, AuthenticationError) as exc:
                st.error(str(exc))
            else:
                st.success("Password updated successfully using Argon2id.")
