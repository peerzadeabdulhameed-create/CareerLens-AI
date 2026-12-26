"""Focused unit & AppTest tests for the enhanced Admin Control Center."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.admin_ops import (
    get_admin_analytics_payload,
    get_extended_admin_dashboard,
    get_job_feed_admin_details,
    get_user_governance_detail_admin,
    list_companies_directory_admin,
    list_vacancies_admin,
    moderate_vacancy_admin,
    review_user_account,
)
from careerlens.db.connection import DbContext, get_connection, transaction
from careerlens.db.schema import init_database
from careerlens.providers.companies import ALL_EMPLOYERS_COMBINED
from careerlens.security.audit import list_audit_events
from careerlens.security.auth import AuthorizationError, register_user


def _seed_admin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "admin_cc.db"
    uploads = tmp_path / "uploads"
    backups = tmp_path / "backups"
    logs = tmp_path / "logs"
    monkeypatch.setenv("CAREERLENS_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(backups))
    monkeypatch.setenv("CAREERLENS_LOGS_DIR", str(logs))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setenv("CAREERLENS_USE_SECRET_STORAGE", "0")
    settings = load_settings(project_root=PROJECT_ROOT)

    init_database(db_path)
    ensure_active_dataset_loaded(
        db_path,
        processed_dir=PROJECT_ROOT / "data" / "processed",
        backups_dir=backups,
    )

    admin = register_user(
        db_path,
        username="cc_admin",
        email="cc.admin@example.in",
        full_name="CC Admin",
        password="AdminStrongPassword2026!",
        role="admin",
        allow_admin_creation=True,
        require_manual_approval=False,
    )
    student = register_user(
        db_path,
        username="cc_student",
        email="cc.student@example.in",
        full_name="CC Student",
        password="StudentStrongPassword2026!",
        role="user",
        require_manual_approval=False,
    )
    return db_path, settings, admin, student


def _insert_sample_vacancies_and_telemetry(db_path: Path) -> dict[str, int]:
    now = datetime.now(UTC)
    now_iso = now.isoformat(timespec="seconds")
    old_iso = (now - timedelta(days=45)).isoformat(timespec="seconds")
    exp_iso = (now + timedelta(days=14)).isoformat(timespec="seconds")
    ids: dict[str, int] = {}

    with transaction(db_path, context=DbContext(system_scope=True)) as conn:
        specs = [
            (
                "job_ok",
                "company_feeds",
                "ext-job-1",
                "hash-job-1",
                "Software Engineer Python",
                "Amazon",
                "Bengaluru, Karnataka",
                "Bengaluru",
                "full-time",
                "junior",
                "verified_official",
                "confirmed_no_fee",
                "[]",
                "active",
                True,
                now_iso,
            ),
            (
                "intern_pending",
                "unstop",
                "ext-int-1",
                "hash-int-1",
                "Backend Intern",
                "UnknownStartup Labs",
                "Pune, Maharashtra",
                "Pune",
                "internship",
                "internship",
                "pending_admin_review",
                "unknown",
                json.dumps(["manual_check_required"]),
                "active",
                True,
                now_iso,
            ),
            (
                "intern_fee",
                "ashby",
                "ext-int-2",
                "hash-int-2",
                "Paid Training Intern",
                "AWS",
                "Hyderabad, Telangana",
                "Hyderabad",
                "internship",
                "internship",
                "blocked_fee_required",
                "fee_required",
                json.dumps(["training_fee_mentioned"]),
                "withdrawn",
                False,
                now_iso,
            ),
        ]
        for (
            key,
            provider,
            ext_id,
            dhash,
            title,
            company,
            loc_raw,
            city,
            emp_type,
            exp_tier,
            safety,
            fee,
            flags_json,
            avail,
            is_act,
            fetched,
        ) in specs:
            row = conn.execute(
                """
                INSERT INTO job_vacancies (
                    provider_name, external_job_id, dedup_hash, title, company_name,
                    location_raw, city, state, country, is_remote, description_snippet,
                    redirect_url, raw_payload_hash, fetched_at, expires_at, is_active,
                    employment_type, experience_tier, safety_status, fee_status,
                    safety_flags_json, availability_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 'India', FALSE, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id;
                """,
                (
                    provider,
                    ext_id,
                    dhash,
                    title,
                    company,
                    loc_raw,
                    city,
                    f"{title} role description",
                    "https://example.in/jobs/" + ext_id,
                    "raw-" + ext_id,
                    fetched,
                    exp_iso,
                    is_act,
                    emp_type,
                    exp_tier,
                    safety,
                    fee,
                    flags_json,
                    avail,
                ),
            ).fetchone()
            assert row is not None
            ids[key] = int(row["id"])

        # API telemetry: 2 calls to unstop (1 fail) recent, 1 call to ashby (ok) older than 30d
        conn.executemany(
            """
            INSERT INTO api_usage_log (
                provider_name, endpoint, http_status, latency_ms, success, error_code, requested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            [
                ("unstop", "/api/public/live", 200, 220, True, None, now_iso),
                ("unstop", "/api/public/live", 500, 450, False, "server_error", now_iso),
                ("ashby", "/posting-api/job-board", 200, 310, True, None, old_iso),
            ],
        )
    return ids


def test_new_admin_ops_enforce_rbac_for_non_admin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _, _, student = _seed_admin_env(tmp_path, monkeypatch)
    ids = _insert_sample_vacancies_and_telemetry(db_path)

    with pytest.raises(AuthorizationError):
        list_vacancies_admin(db_path, actor=student)
    with pytest.raises(AuthorizationError):
        moderate_vacancy_admin(
            db_path, actor=student, vacancy_id=ids["intern_pending"], action="verify"
        )
    with pytest.raises(AuthorizationError):
        list_companies_directory_admin(db_path, actor=student)
    with pytest.raises(AuthorizationError):
        get_user_governance_detail_admin(db_path, actor=student, target_user_id=student.id)
    with pytest.raises(AuthorizationError):
        get_admin_analytics_payload(db_path, actor=student, days_window=30)


def test_dashboard_metrics_and_provider_status_include_ashby_unstop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, settings, admin, _ = _seed_admin_env(tmp_path, monkeypatch)
    _insert_sample_vacancies_and_telemetry(db_path)

    stats = get_extended_admin_dashboard(db_path, settings, actor=admin)
    assert stats["active_vacancies_count"] == 2
    assert stats["active_jobs_count"] == 1
    assert stats["active_internships_count"] == 1
    assert stats["pending_vacancy_reviews"] == 2
    assert stats["pending_admin_review_only"] == 1
    assert stats["blocked_fee_count"] == 1
    assert stats["distinct_companies_count"] == 2
    assert stats["verified_employers_count"] == len(ALL_EMPLOYERS_COMBINED)
    assert stats["is_postgres"] is False
    assert stats["db_backend_label"] == "SQLite WAL"

    feed_rep = get_job_feed_admin_details(db_path, settings, actor=admin)
    prov_names = {row["Provider"] for row in feed_rep["provider_status"]}
    assert "Ashby Public API" in prov_names
    assert "Unstop Public API" in prov_names


def test_list_and_moderate_vacancies_audit_and_cache_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _, admin, _ = _seed_admin_env(tmp_path, monkeypatch)
    ids = _insert_sample_vacancies_and_telemetry(db_path)

    # Filtering & pagination
    all_res = list_vacancies_admin(db_path, actor=admin, limit=2, offset=0)
    assert all_res["total"] == 3 and len(all_res["rows"]) == 2
    # Needs-review prioritizes pending/blocked
    nr = list_vacancies_admin(db_path, actor=admin, safety_status="needs_review")
    assert nr["total"] == 2
    jobs_only = list_vacancies_admin(db_path, actor=admin, employment_type="job")
    assert jobs_only["total"] == 1 and jobs_only["rows"][0]["id"] == ids["job_ok"]
    interns = list_vacancies_admin(db_path, actor=admin, employment_type="internship")
    assert interns["total"] == 2
    search = list_vacancies_admin(db_path, actor=admin, search_query="unknownstartup")
    assert search["total"] == 1

    # Invalid action & missing ID
    with pytest.raises(ValueError, match="Unsupported"):
        moderate_vacancy_admin(
            db_path, actor=admin, vacancy_id=ids["job_ok"], action="drop_table"  # type: ignore[arg-type]
        )
    with pytest.raises(KeyError):
        moderate_vacancy_admin(db_path, actor=admin, vacancy_id=999999, action="verify")

    # Verify, flag, archive, restore (keeping fee-block safety status intact!), block_fee
    with (
        patch("careerlens.providers.manager.invalidate_vacancy_analytics_cache") as inv_ana,
        patch("careerlens.providers.manager.invalidate_prune_ttl_cache") as inv_prune,
    ):
        v_ok = moderate_vacancy_admin(
            db_path,
            actor=admin,
            vacancy_id=ids["intern_pending"],
            action="verify",
            reason="Checked official careers page",
        )
        assert v_ok["safety_status"] == "verified_official"
        assert v_ok["fee_status"] == "confirmed_no_fee"
        assert bool(v_ok["is_active"]) is True
        assert inv_ana.call_count == 1
        assert inv_prune.call_count == 1

        v_flag = moderate_vacancy_admin(
            db_path, actor=admin, vacancy_id=ids["job_ok"], action="flag", reason="Double check"
        )
        assert v_flag["safety_status"] == "pending_admin_review"

        v_arch = moderate_vacancy_admin(
            db_path, actor=admin, vacancy_id=ids["job_ok"], action="archive", reason="Filled"
        )
        assert bool(v_arch["is_active"]) is False
        assert v_arch["availability_status"] == "withdrawn"

        # Restore must NOT clear blocked_fee_required safety_status
        v_rest = moderate_vacancy_admin(
            db_path, actor=admin, vacancy_id=ids["intern_fee"], action="restore", reason="Re-open"
        )
        assert bool(v_rest["is_active"]) is True
        assert v_rest["safety_status"] == "blocked_fee_required"

        v_blk = moderate_vacancy_admin(
            db_path,
            actor=admin,
            vacancy_id=ids["intern_pending"],
            action="block_fee",
            reason="Registration fee requested",
        )
        assert v_blk["safety_status"] == "blocked_fee_required"
        assert v_blk["fee_status"] == "fee_required"
        assert bool(v_blk["is_active"]) is False

    events = list_audit_events(db_path, actor=admin, limit=25)
    actions = {e["action"] for e in events}
    assert {
        "admin_vacancy_verify",
        "admin_vacancy_flag",
        "admin_vacancy_archive",
        "admin_vacancy_restore",
        "admin_vacancy_block_fee",
    }.issubset(actions)


def test_companies_directory_merges_verified_and_unverified_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _, admin, _ = _seed_admin_env(tmp_path, monkeypatch)
    _insert_sample_vacancies_and_telemetry(db_path)

    full = list_companies_directory_admin(db_path, actor=admin, limit=50, offset=0)
    assert full["verified_total"] == len(ALL_EMPLOYERS_COMBINED)
    assert full["unverified_db_total"] == 1
    assert full["total"] == len(ALL_EMPLOYERS_COMBINED) + 1

    amazon_res = list_companies_directory_admin(
        db_path, actor=admin, search_query="amazon", verified_filter="Verified"
    )
    amazon_entry = next(r for r in amazon_res["rows"] if r["company_name"] == "Amazon")
    assert amazon_entry["active_jobs"] == 1
    assert amazon_entry["verified"] is True

    unv = list_companies_directory_admin(
        db_path, actor=admin, verified_filter="Unverified (DB Only)"
    )
    assert unv["total"] == 1
    assert unv["rows"][0]["company_name"] == "UnknownStartup Labs"
    assert unv["rows"][0]["active_internships"] == 1


def test_user_governance_detail_omits_sensitive_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _, admin, student = _seed_admin_env(tmp_path, monkeypatch)
    review_user_account(
        db_path,
        actor=admin,
        target_user_id=student.id,
        new_status="suspended",
        reason="Temporary audit hold",
    )
    review_user_account(
        db_path,
        actor=admin,
        target_user_id=student.id,
        new_status="approved",
        reason="Audit cleared",
    )

    detail = get_user_governance_detail_admin(db_path, actor=admin, target_user_id=student.id)
    user_info = detail["user"]
    assert user_info["username"] == "cc_student"
    for forbidden_key in ("password_hash", "mfa_secret", "mfa_secret_encrypted", "otp_hash"):
        assert forbidden_key not in user_info
    # Registration auto-approval + suspend + re-approve = 3 newest-first history rows
    assert len(detail["approval_history"]) == 3
    assert [h["new_status"] for h in detail["approval_history"]] == [
        "approved",
        "suspended",
        "approved",
    ]
    assert detail["approval_history"][0]["reason"] == "Audit cleared"
    assert isinstance(detail["counts"], dict) and "resumes" in detail["counts"]

    # Raw JSON serialization check: no hash prefix leaks anywhere
    serialized = json.dumps(detail)
    assert "$argon2" not in serialized


def test_analytics_payload_time_window_and_new_series(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _, admin, student = _seed_admin_env(tmp_path, monkeypatch)
    _insert_sample_vacancies_and_telemetry(db_path)
    review_user_account(
        db_path, actor=admin, target_user_id=student.id, new_status="suspended", reason="check"
    )

    all_time = get_admin_analytics_payload(db_path, actor=admin, days_window=None)
    assert all_time["days_window"] is None
    rel_all = {r["provider"]: r for r in all_time["provider_reliability"]}
    assert set(rel_all.keys()) == {"unstop", "ashby"}
    assert rel_all["unstop"]["calls"] == 2
    assert rel_all["unstop"]["errors"] == 1
    assert rel_all["unstop"]["failure_rate_pct"] == 50.0
    assert {r["type"]: r["count"] for r in all_time["vacancy_split"]} == {
        "Jobs": 1,
        "Internships": 1,
    }
    assert len(all_time["approval_trends"]) >= 1

    last_7 = get_admin_analytics_payload(db_path, actor=admin, days_window=7)
    assert last_7["days_window"] == 7
    rel_7 = {r["provider"]: r for r in last_7["provider_reliability"]}
    assert "unstop" in rel_7
    assert "ashby" not in rel_7  # older than 45d


def test_admin_control_center_apptest_pages_and_lazy_tabs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _, admin, student = _seed_admin_env(tmp_path, monkeypatch)
    _insert_sample_vacancies_and_telemetry(db_path)

    view_calls = [
        ("from views.admin_view import render_admin_dashboard_page; render_admin_dashboard_page()", {}),
        ("from views.admin_users_view import render_admin_approvals_page; render_admin_approvals_page()", {"cl_adm_approvals_tab": "Job & Internship Moderation"}),
        ("from views.admin_users_view import render_admin_users_page; render_admin_users_page()", {}),
        ("from views.admin_view import render_admin_jobs_page; render_admin_jobs_page()", {"cl_admin_jobs_hub_tab": "Companies Directory"}),
        ("from views.admin_view import render_admin_jobs_page; render_admin_jobs_page()", {"cl_admin_jobs_hub_tab": "Internships"}),
        ("from views.admin_view import render_admin_analytics_page; render_admin_analytics_page()", {}),
        ("from views.admin_data_view import render_admin_taxonomy_page; render_admin_taxonomy_page()", {"cl_adm_taxonomy_tab": "Skills & Mappings"}),
        ("from views.admin_data_view import render_admin_security_page; render_admin_security_page()", {"cl_adm_security_tab": "Security Audit Log"}),
        ("from views.admin_view import render_admin_data_management_page; render_admin_data_management_page()", {}),
    ]

    # Admin renders every upgraded page & lazy tab cleanly
    for stmt, preset in view_calls:
        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{stmt}
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = admin.id
        at.session_state["careerlens_session_portal"] = "admin"
        for k, v in preset.items():
            at.session_state[k] = v
        at.run()
        assert not at.exception, f"Exception on {stmt}: {at.exception}"

        # Confirm explicit read-only integrity notice on Security Audit Log
        if preset.get("cl_adm_security_tab") == "Security Audit Log":
            info_text = " ".join(i.value for i in at.info)
            assert "Read-only evidence integrity" in info_text

    # Student is denied on updated pages
    for stmt in (
        "from views.admin_view import render_admin_jobs_page; render_admin_jobs_page()",
        "from views.admin_users_view import render_admin_approvals_page; render_admin_approvals_page()",
    ):
        at_stu = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{stmt}
""",
            default_timeout=20,
        )
        at_stu.session_state["careerlens_user_id"] = student.id
        at_stu.session_state["careerlens_session_portal"] = "user"
        at_stu.run()
        assert not at_stu.exception
        assert len(at_stu.error) >= 1

    # Sanity check direct connection didn't leave stray locks
    conn = get_connection(db_path, read_only=True, context=DbContext(system_scope=True))
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
    finally:
        conn.close()
