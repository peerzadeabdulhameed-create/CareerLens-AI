"""Comprehensive Phase 7 tests: Dual Portals, Approval Workflow, RBAC, MFA & Admin Console."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.admin_ops import (
    add_or_update_reference_skill,
    add_reference_occupation,
    admin_delete_user_account,
    export_reference_taxonomy_csv,
    get_admin_analytics_payload,
    get_ai_and_system_monitoring,
    get_extended_admin_dashboard,
    get_job_feed_admin_details,
    import_reference_occupations_csv,
    list_admin_notifications,
    list_auth_events_admin,
    list_user_approval_history,
    review_user_account,
    search_users_admin,
    update_system_setting,
    upsert_learning_resource_admin,
    upsert_occupation_skill_link,
)
from careerlens.db.connection import get_connection, transaction
from careerlens.db.repositories import append_ai_coach_message
from careerlens.db.schema import init_database
from careerlens.nlp.matcher import CareerMatcher
from careerlens.nlp.roadmap import lookup_official_learning_resource
from careerlens.security.audit import list_audit_events
from careerlens.security.auth import (
    AccountRejectedError,
    AccountSuspendedError,
    AuthenticationError,
    AuthorizationError,
    InvalidMfaCodeError,
    MfaRequiredError,
    PendingApprovalError,
    PortalMismatchError,
    authenticate_user,
    compute_totp_code,
    disable_admin_mfa,
    enable_admin_mfa,
    generate_totp_secret,
    issue_password_reset_token,
    redeem_password_reset_token,
    register_user,
)
from careerlens.ui.runtime import (
    SESSION_LAST_ACTIVITY_KEY,
    SESSION_PORTAL_KEY,
    SESSION_USER_ID_KEY,
    get_current_user,
    sign_in_session,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_min_taxonomy(db_path: Path) -> None:
    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO Phase7 Test",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-p7",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.01",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend Engineer"],
                "description": "Python FastAPI and SQL microservices.",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python programming",
                "source_attribution": "ESCO",
            }
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"}
        ],
        strict_mode=True,
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)


def test_dual_portal_isolation_approval_workflow_and_last_admin_guard(tmp_path: Path) -> None:
    """Verify portal isolation, manual approval queue, rejection, suspension & last-admin guard."""
    db_path = tmp_path / "p7_approval.db"
    init_database(db_path)

    admin = register_user(
        db_path,
        username="ops.admin",
        email="ops@example.in",
        full_name="Ops Admin",
        password="AdminStrong2026",
        role="admin",
        allow_admin_creation=True,
    )
    assert admin.approval_status == "approved"

    # Admin must NOT sign into User Portal, and standard users must NOT sign into Admin Portal
    with pytest.raises(PortalMismatchError):
        authenticate_user(
            db_path, identifier="ops.admin", password="AdminStrong2026", required_portal="user"
        )

    # Enable manual approval mode
    update_system_setting(
        db_path,
        actor=admin,
        setting_key="require_manual_user_approval",
        setting_value="1",
    )

    pending_user = register_user(
        db_path,
        username="meera.k",
        email="meera@example.in",
        full_name="Meera Krishnan",
        password="UserStrong2026",
    )
    assert pending_user.approval_status == "pending"
    assert pending_user.is_active is False

    # Admin notification must exist
    notifs = list_admin_notifications(db_path, actor=admin, unread_only=True)
    assert any("meera.k" in n["title"] for n in notifs)

    # Pending user cannot log into User Portal OR Admin Portal
    with pytest.raises(PendingApprovalError):
        authenticate_user(
            db_path, identifier="meera.k", password="UserStrong2026", required_portal="user"
        )
    with pytest.raises(PortalMismatchError):
        authenticate_user(
            db_path, identifier="meera.k", password="UserStrong2026", required_portal="admin"
        )

    # Admin approves Meera -> logs history & unlocks login
    review_user_account(
        db_path,
        actor=admin,
        target_user_id=pending_user.id,
        new_status="approved",
        reason="Verified student enrollment",
    )
    logged_meera = authenticate_user(
        db_path, identifier="meera@example.in", password="UserStrong2026", required_portal="user"
    )
    assert logged_meera.approval_status == "approved"
    with pytest.raises(PortalMismatchError):
        authenticate_user(
            db_path, identifier="meera.k", password="UserStrong2026", required_portal="admin"
        )

    # Suspend & reactivate
    review_user_account(
        db_path,
        actor=admin,
        target_user_id=pending_user.id,
        new_status="suspended",
        reason="Temporary policy check",
    )
    with pytest.raises(AccountSuspendedError):
        authenticate_user(
            db_path, identifier="meera.k", password="UserStrong2026", required_portal="user"
        )

    review_user_account(
        db_path,
        actor=admin,
        target_user_id=pending_user.id,
        new_status="approved",
        reason="Cleared",
    )

    # Reject a second registration
    rejected_u = register_user(
        db_path,
        username="spam.reg",
        email="spam@example.in",
        full_name="Spam Candidate",
        password="UserStrong2026",
    )
    review_user_account(
        db_path,
        actor=admin,
        target_user_id=rejected_u.id,
        new_status="rejected",
        reason="Incomplete identity check",
    )
    with pytest.raises(AccountRejectedError, match="Incomplete identity check"):
        authenticate_user(
            db_path, identifier="spam.reg", password="UserStrong2026", required_portal="user"
        )

    # Last active admin protection & self-action blocks
    with pytest.raises(ValueError, match="own active account"):
        review_user_account(
            db_path, actor=admin, target_user_id=admin.id, new_status="suspended", reason="no"
        )
    with pytest.raises(ValueError, match="own active account"):
        admin_delete_user_account(db_path, actor=admin, target_user_id=admin.id)

    second_admin = register_user(
        db_path,
        username="ops.admin2",
        email="ops2@example.in",
        full_name="Second Admin",
        password="AdminStrong2026",
        role="admin",
        allow_admin_creation=True,
    )
    # Suspend second_admin OK because ops.admin remains active
    review_user_account(
        db_path, actor=admin, target_user_id=second_admin.id, new_status="suspended", reason="off"
    )
    # Now second_admin tries to suspend ops.admin (wait: reactivate 2nd -> only 1 left test)
    review_user_account(
        db_path, actor=admin, target_user_id=second_admin.id, new_status="approved", reason="on"
    )
    with transaction(db_path) as conn:
        conn.execute(
            "UPDATE users SET is_active = 0, approval_status = 'suspended' WHERE id = ?;",
            (admin.id,),
        )
    # second_admin is now the last active admin -> must NOT suspend self or last active admin
    with pytest.raises(ValueError, match="own active account"):
        review_user_account(
            db_path,
            actor=second_admin,
            target_user_id=second_admin.id,
            new_status="suspended",
            reason="block",
        )
    # Verify approval history exists
    hist = list_user_approval_history(db_path, actor=second_admin, target_user_id=pending_user.id)
    assert len(hist) >= 3
    assert len(list_auth_events_admin(db_path, actor=second_admin)) >= 5


def test_admin_mfa_password_recovery_and_rbac_blocking(tmp_path: Path) -> None:
    """Verify TOTP MFA, single-use hashed recovery tokens, and non-admin RBAC denial."""
    db_path = tmp_path / "p7_mfa_rec.db"
    init_database(db_path)
    _seed_min_taxonomy(db_path)

    admin = register_user(
        db_path,
        username="sec.admin",
        email="secadmin@example.in",
        full_name="Sec Admin",
        password="AdminStrong2026",
        role="admin",
        allow_admin_creation=True,
    )
    cand = register_user(
        db_path,
        username="arjun.dev",
        email="arjun@example.in",
        full_name="Arjun Menon",
        password="UserStrong2026",
    )

    # Standard user MUST be blocked from every Admin backend function & audit recorded
    settings = load_settings(project_root=tmp_path)
    for fn in (
        lambda: get_extended_admin_dashboard(db_path, settings, actor=cand),
        lambda: search_users_admin(db_path, actor=cand),
        lambda: review_user_account(
            db_path, actor=cand, target_user_id=cand.id, new_status="approved", reason="escalate"
        ),
        lambda: add_reference_occupation(
            db_path,
            actor=cand,
            title="Hacked Role",
            category_name="Python Development",
            isco_group="2512",
            description="Unauthorized role edit test.",
        ),
        lambda: get_ai_and_system_monitoring(db_path, settings, actor=cand),
        lambda: get_admin_analytics_payload(db_path, actor=cand),
        lambda: get_job_feed_admin_details(db_path, settings, actor=cand),
        lambda: issue_password_reset_token(db_path, actor=cand, target_user_id=admin.id),
    ):
        with pytest.raises(AuthorizationError):
            fn()

    denied = list_audit_events(db_path, status_filter="denied")
    assert len(denied) >= 8

    # Admin MFA TOTP lifecycle
    secret = generate_totp_secret()
    with pytest.raises(InvalidMfaCodeError):
        enable_admin_mfa(db_path, actor=admin, secret=secret, verification_code="000000")
    live_code = compute_totp_code(secret)
    enable_admin_mfa(db_path, actor=admin, secret=secret, verification_code=live_code)

    with pytest.raises(MfaRequiredError):
        authenticate_user(
            db_path, identifier="sec.admin", password="AdminStrong2026", required_portal="admin"
        )
    with pytest.raises(InvalidMfaCodeError):
        authenticate_user(
            db_path,
            identifier="sec.admin",
            password="AdminStrong2026",
            required_portal="admin",
            totp_code="999999",
        )
    authed_mfa = authenticate_user(
        db_path,
        identifier="sec.admin",
        password="AdminStrong2026",
        required_portal="admin",
        totp_code=compute_totp_code(secret),
    )
    assert authed_mfa.mfa_enabled is True
    disable_admin_mfa(db_path, actor=authed_mfa, current_password="AdminStrong2026")

    # Single-use hashed password recovery token lifecycle
    raw_tok, _ = issue_password_reset_token(db_path, actor=admin, target_user_id=cand.id)
    conn = get_connection(db_path, read_only=True)
    try:
        stored_hash = conn.execute(
            "SELECT token_hash FROM password_reset_tokens WHERE user_id = ?;", (cand.id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert stored_hash != raw_tok

    redeem_password_reset_token(
        db_path, identifier="arjun.dev", raw_token=raw_tok, new_password="RecoveredPass2026"
    )
    assert (
        authenticate_user(
            db_path, identifier="arjun.dev", password="RecoveredPass2026", required_portal="user"
        ).id
        == cand.id
    )
    # Reuse blocked
    with pytest.raises(AuthenticationError):
        redeem_password_reset_token(
            db_path, identifier="arjun.dev", raw_token=raw_tok, new_password="AnotherPass2026"
        )


def test_admin_taxonomy_crud_privacy_safe_monitoring_and_session_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Admin taxonomy updates reach CareerMatcher, chat privacy holds, and timeout works."""
    db_path = tmp_path / "p7_tax_mon.db"
    init_database(db_path)
    _seed_min_taxonomy(db_path)

    admin = register_user(
        db_path,
        username="cur.admin",
        email="curadmin@example.in",
        full_name="Curator Admin",
        password="AdminStrong2026",
        role="admin",
        allow_admin_creation=True,
    )
    cand = register_user(
        db_path,
        username="kavya.c",
        email="kavya@example.in",
        full_name="Kavya C",
        password="UserStrong2026",
    )

    # Admin adds occupation + skill + link -> CareerMatcher picks it up immediately
    new_occ = add_reference_occupation(
        db_path,
        actor=admin,
        title="FastAPI Platform Specialist",
        category_name="Backend Development",
        isco_group="2512",
        description="Build asynchronous FastAPI web backends with GraphQL and Redis.",
    )
    new_sk = add_or_update_reference_skill(
        db_path, actor=admin, preferred_label="GraphQL", skill_type="tool_tech"
    )
    upsert_occupation_skill_link(
        db_path,
        actor=admin,
        occupation_id=int(new_occ["id"]),
        skill_id=int(new_sk["id"]),
        relation_type="essential",
    )
    matcher = CareerMatcher.from_database(db_path)
    assert any("FastAPI Platform Specialist" in occ.title for occ in matcher.profiles)

    # CSV export & validated import
    csv_out = export_reference_taxonomy_csv(db_path, actor=admin)
    assert "FastAPI Platform Specialist" in csv_out
    imp_res = import_reference_occupations_csv(
        db_path,
        actor=admin,
        csv_bytes=(
            b"title,category_name,isco_group,description\n"
            b"Cloud SRE Intern,DevOps,2523,Monitor Linux and Kubernetes infrastructure.\n"
            b"Non-IT Baker,Bakery,7512,Bake sourdough bread.\n"
        ),
    )
    assert imp_res["inserted"] == 1
    assert len(imp_res["rejected_rows"]) == 1

    # Custom learning resource reflected cleanly in roadmap lookup
    upsert_learning_resource_admin(
        db_path,
        actor=admin,
        skill_keyword="graphql",
        resource_label="GraphQL Official Introduction",
        resource_url="https://graphql.org/learn/",
    )
    found_res = lookup_official_learning_resource("GraphQL APIs", db_path=db_path)
    assert found_res == ("GraphQL Official Introduction", "https://graphql.org/learn/")

    # Monitoring NEVER leaks private user AI coach text or API keys
    secret_chat = "PRIVATE_USER_CONFIDENTIAL_NOTE_98765"
    append_ai_coach_message(
        db_path,
        actor=cand,
        target_user_id=cand.id,
        role="user",
        provider_name="user",
        message_text=secret_chat,
    )
    fake_settings = load_settings(
        project_root=tmp_path,
        environ={"ADZUNA_APP_ID": "SECRET_ID_1234", "ADZUNA_APP_KEY": "SECRET_KEY_5678"},
    )
    mon = get_ai_and_system_monitoring(db_path, fake_settings, actor=admin)
    jf = get_job_feed_admin_details(db_path, fake_settings, actor=admin)
    assert mon["coach_messages_total"] == 1
    assert secret_chat not in str(mon)
    assert "SECRET_ID_1234" not in str(jf)
    assert "SECRET_KEY_5678" not in str(jf)

    # Session timeout enforces automatic logout on stale activity
    import streamlit as st

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    st.session_state.clear()
    sign_in_session(cand, portal="user")
    assert get_current_user(db_path) is not None
    st.session_state[SESSION_LAST_ACTIVITY_KEY] = (
        datetime.now(UTC) - timedelta(minutes=120)
    ).isoformat(timespec="seconds")
    assert get_current_user(db_path) is None
    assert SESSION_USER_ID_KEY not in st.session_state
    assert SESSION_PORTAL_KEY not in st.session_state


def test_phase7_portals_and_admin_views_apptest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify dual Auth Landing, Admin Portal pages render, and standard user RBAC denial."""
    db_path = tmp_path / "p7_views.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    uploads.mkdir(parents=True, exist_ok=True)
    backups.mkdir(parents=True, exist_ok=True)
    init_database(db_path)
    _seed_min_taxonomy(db_path)

    admin = register_user(
        db_path,
        username="ui.admin",
        email="uiadmin@example.in",
        full_name="UI Admin",
        password="AdminStrong2026",
        role="admin",
        allow_admin_creation=True,
    )
    std_user = register_user(
        db_path,
        username="ui.cand",
        email="uicand@example.in",
        full_name="UI Candidate",
        password="UserStrong2026",
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(backups))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    # 1. Unified animated auth landing + dispatcher mode/role validation
    from views.auth_view import dispatch_auth_submission

    at_auth = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.auth_view import render_auth_page
render_auth_page()
""",
        default_timeout=20,
    ).run()
    assert not at_auth.exception
    assert len(at_auth.tabs) == 0

    auth_state: dict[str, object] = {}
    assert (
        dispatch_auth_submission(
            db_path, {"action": "mode", "mode": "register"}, session=auth_state
        ).mode
        == "register"
    )
    assert (
        dispatch_auth_submission(
            db_path, {"action": "mode", "mode": "recover"}, session=auth_state
        ).mode
        == "recover"
    )
    adm_res = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "ui.admin", "password": "AdminStrong2026"},
        session=auth_state,
    )
    assert adm_res.authenticated and adm_res.user is not None and adm_res.user.role == "admin"

    # 2 & 3. Standard user denied cleanly, Admin user renders all Admin Portal views
    admin_view_calls = (
        "from views.admin_view import render_admin_dashboard_page; "
        "render_admin_dashboard_page()",
        "from views.admin_users_view import render_admin_users_page; render_admin_users_page()",
        "from views.admin_users_view import render_admin_approvals_page; "
        "render_admin_approvals_page()",
        "from views.admin_data_view import render_admin_taxonomy_page; "
        "render_admin_taxonomy_page()",
        "from views.admin_data_view import render_admin_security_page; "
        "render_admin_security_page()",
        "from views.admin_view import render_admin_jobs_page; render_admin_jobs_page()",
        "from views.admin_view import render_admin_monitoring_page; "
        "render_admin_monitoring_page()",
        "from views.admin_view import render_admin_analytics_page; render_admin_analytics_page()",
    )
    for imp_stmt in admin_view_calls:
        at_denied = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{imp_stmt}
""",
            default_timeout=20,
        )
        at_denied.session_state["careerlens_user_id"] = std_user.id
        at_denied.session_state["careerlens_session_portal"] = "user"
        at_denied.run()
        assert not at_denied.exception
        assert any("Authentication and appropriate permissions" in e.value for e in at_denied.error)

    for imp_stmt in admin_view_calls:
        at_adm = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{imp_stmt}
""",
            default_timeout=20,
        )
        at_adm.session_state["careerlens_user_id"] = admin.id
        at_adm.session_state["careerlens_session_portal"] = "admin"
        at_adm.run()
        assert not at_adm.exception


def test_manage_local_accounts_cli_creates_and_resets_without_plaintexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify CLI provisioning creates approved careeradmin/careertest & resets passwords safely."""
    import scripts.manage_local_accounts as cli_mod

    db_path = tmp_path / "cli_accounts.db"
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    monkeypatch.setattr(
        "sys.argv",
        ["manage_local_accounts.py", "--create-missing", "--generate-temp", "--quiet"],
    )
    rc_create = cli_mod.main()
    assert rc_create == 0
    out_create = capsys.readouterr().out
    assert "@careeradmin" in out_create and "role=ADMIN" in out_create
    assert "@careertest" in out_create and "role=USER" in out_create
    assert "status=APPROVED" in out_create
    assert "Temporary password" not in out_create

    # Running --create-missing again preserves existing accounts without overwriting
    monkeypatch.setattr(
        "sys.argv",
        ["manage_local_accounts.py", "--create-missing", "--generate-temp", "--quiet"],
    )
    assert cli_mod.main() == 0
    out_skip = capsys.readouterr().out
    assert "[SKIP]" in out_skip

    # Verify reset with --generate-temp produces valid Argon2id credentials for unified login
    monkeypatch.setattr(
        "sys.argv",
        [
            "manage_local_accounts.py",
            "--reset-password",
            "--username",
            "careeradmin",
            "--generate-temp",
        ],
    )
    assert cli_mod.main() == 0
    out_reset = capsys.readouterr().out
    assert "Temporary password (shown once): " in out_reset
    generated_pw = (
        out_reset.split("Temporary password (shown once): ", 1)[1].strip().splitlines()[0]
    )
    res = authenticate_user(
        db_path,
        identifier="careeradmin",
        password=generated_pw,
        required_portal="any",
    )
    assert res.role == "admin" and res.approval_status == "approved"

