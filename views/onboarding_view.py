"""Short 4-step Jitter-inspired Onboarding View connected to user career profiles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st
import streamlit.components.v1 as components

from careerlens.db.repositories import complete_user_onboarding, get_user_career_profile
from careerlens.security.auth import AuthenticatedUser
from careerlens.ui.components import inject_unauthenticated_viewport_css
from careerlens.ui.runtime import (
    get_db_target,
    get_runtime_settings,
    require_page_access,
    set_flash_message,
)

_ONBOARDING_STAGE_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "careerlens" / "ui" / "onboarding_stage"
)
_careerlens_onboarding_stage = components.declare_component(
    "careerlens_onboarding_stage",
    path=str(_ONBOARDING_STAGE_DIR),
)

_LAST_OB_NONCE_KEY = "_cl_onboarding_last_nonce"


def dispatch_onboarding_submission(
    db_path: Path,
    user: AuthenticatedUser,
    payload: dict[str, Any],
    *,
    session: Any | None = None,
) -> bool:
    """Persist onboarding name + user type or skip gracefully; return True when finished."""
    state = st.session_state if session is None else session
    action = str(payload.get("action") or "").strip().lower()
    if action == "complete":
        full_name = str(payload.get("full_name") or user.full_name).strip() or user.full_name
        user_type = str(payload.get("user_type") or "College Student").strip()
        complete_user_onboarding(
            db_path,
            actor=user,
            target_user_id=user.id,
            full_name=full_name,
            user_type=user_type,
        )
        state["_cl_onboarding_just_finished"] = True
        return True
    if action == "skip":
        state["_cl_onboarding_skipped"] = True
        complete_user_onboarding(
            db_path,
            actor=user,
            target_user_id=user.id,
            full_name=user.full_name,
            user_type="College Student",
        )
        return True
    return False


def render_onboarding_page() -> None:
    """Render the full-viewport 4-step Jitter-style CareerLens onboarding experience."""
    settings = get_runtime_settings()
    db_target = get_db_target(settings)
    user = require_page_access(
        db_target,
        allowed_roles=("user", "admin"),
        resource="ui:onboarding",
    )
    if user is None:
        return

    inject_unauthenticated_viewport_css()
    profile = get_user_career_profile(db_target, actor=user, target_user_id=user.id)

    event_val = _careerlens_onboarding_stage(
        initial_name=user.full_name,
        initial_user_type=profile.get("onboarding_user_type") or "",
        key="cl_onboarding_stage",
        default=None,
    )
    if isinstance(event_val, dict):
        nonce = str(event_val.get("nonce") or "")
        if nonce and nonce != st.session_state.get(_LAST_OB_NONCE_KEY):
            st.session_state[_LAST_OB_NONCE_KEY] = nonce
            done = dispatch_onboarding_submission(db_target, user, event_val)
            if done:
                set_flash_message("Workspace personalized cleanly!")
                st.rerun()
