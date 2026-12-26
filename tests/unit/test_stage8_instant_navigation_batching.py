"""Stage 8 tests: instant navigation skeletons, saved_jobs/notifications batching & Coach/Settings/Jobs migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import careerlens.db.repositories as repos
from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed(tmp_path: Path) -> tuple[Path, Any, Any, Any, Any, int, int, int]:
    db_path = tmp_path / "s8.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    init_database(db_path)
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_UPLOADS_DIR": str(uploads),
        },
    )
    ensure_active_dataset_loaded(db_path, processed_dir=settings.processed_data_dir)
    alice = register_user(
        db_path,
        username="s8_alice",
        full_name="Alice Eight",
        email="alice8@example.in",
        password="StrongPassword!123",
    )
    bob = register_user(
        db_path,
        username="s8_bob",
        full_name="Bob Eight",
        email="bob8@example.in",
        password="StrongPassword!123",
    )
    admin = register_user(
        db_path,
        username="s8_admin",
        full_name="Admin Eight",
        email="admin8@example.in",
        password="StrongPassword!123",
    )
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;",
        (admin.id,),
    )
    conn.commit()
    conn.close()
    admin = admin.model_copy(update={"role": "admin", "approval_status": "approved"})

    r1 = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_1.txt",
        content=b"Alice Eight\nSkills: Python, SQL, Git\nEducation: B.Tech CSE 2027\n",
    )
    r2 = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_2.txt",
        content=b"Alice Eight\nSkills: Python, SQL, FastAPI, Docker\nEducation: B.Tech CSE 2027\n",
    )
    rb = process_and_store_resume(
        db_path,
        uploads,
        actor=bob,
        filename="bob_1.txt",
        content=b"Bob Eight\nSkills: Java, Spring Boot\nEducation: B.Tech IT 2027\n",
    )

    repos.save_user_job(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        provider_name="greenhouse",
        external_job_id="s8-job-1",
        dedup_hash="s8-dedup-hash-1",
        title="Python Backend Intern",
        company_name="Acme Labs",
        location_raw="Bengaluru, India",
        is_remote=False,
        category_tag="internship",
        redirect_url="https://example.com/jobs/s8-job-1",
        salary_text="INR 25,000/month",
        skill_match_pct=88.0,
    )
    repos.sync_user_notifications(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        notifications=[
            {
                "notif_key": "s8-notif-unread",
                "severity": "info",
                "title": "Unread Notice",
                "message": "Check your roadmap progress.",
            },
            {
                "notif_key": "s8-notif-read",
                "severity": "info",
                "title": "Read Notice",
                "message": "Welcome to CareerLens.",
            },
        ],
    )
    notifs = repos.list_user_notifications(db_path, actor=alice, target_user_id=alice.id)
    for n in notifs:
        if n["title"] == "Read Notice":
            repos.mark_notification_read(db_path, actor=alice, notification_id=int(n["id"]))

    return (
        db_path,
        settings,
        alice,
        bob,
        admin,
        int(r1.resume_id),
        int(r2.resume_id),
        int(rb.resume_id),
    )


def test_workspace_bundle_saved_jobs_and_notifications_parity_and_security(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """New bundle flags match standalone outputs in 1 read-only conn, block IDOR, allow admin."""
    db_path, _settings, alice, bob, admin, _r1, _r2, _rb = _seed(tmp_path)

    exp_saved = repos.list_saved_jobs(db_path, actor=alice, target_user_id=alice.id)
    exp_notifs = repos.list_user_notifications(db_path, actor=alice, target_user_id=alice.id)
    assert len(exp_saved) == 1
    assert len(exp_notifs) == 2
    assert exp_notifs[0]["is_read"] in (0, False)  # unread first

    # Default flags remain False and return empty lists
    default_bundle = repos.load_user_workspace_bundle(
        db_path, actor=alice, target_user_id=alice.id
    )
    assert default_bundle["saved_jobs"] == []
    assert default_bundle["notifications"] == []

    # Batched read executes in exactly 1 read-only transaction
    from contextlib import contextmanager

    tx_calls = 0
    orig_tx = repos.transaction

    @contextmanager
    def _spy_tx(target: Any, *, read_only: bool = False, context: Any = None, **kw: Any):
        nonlocal tx_calls
        tx_calls += 1
        assert read_only is True
        with orig_tx(target, read_only=read_only, context=context, **kw) as c:
            yield c

    monkeypatch.setattr(repos, "transaction", _spy_tx)
    bundle = repos.load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_saved_jobs=True,
        include_notifications=True,
    )
    assert tx_calls == 1
    assert bundle["saved_jobs"] == exp_saved
    assert bundle["notifications"] == exp_notifs

    # Admin can inspect Alice's bundle with parity
    admin_bundle = repos.load_user_workspace_bundle(
        db_path,
        actor=admin,
        target_user_id=alice.id,
        include_saved_jobs=True,
        include_notifications=True,
    )
    assert admin_bundle["saved_jobs"] == exp_saved
    assert admin_bundle["notifications"] == exp_notifs

    # Bob is denied access to Alice's saved jobs and notifications (IDOR)
    tx_calls = 0
    with pytest.raises(AuthorizationError):
        repos.load_user_workspace_bundle(
            db_path,
            actor=bob,
            target_user_id=alice.id,
            include_saved_jobs=True,
            include_notifications=True,
        )
    assert tx_calls == 0


def test_coach_view_uses_single_workspace_bundle_and_validates_resume_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coach renders via 1 bundle call, rejects bool/foreign resume IDs, keeps standalone helper."""
    import views.coach_view as cv_mod

    db_path, settings, alice, _bob, _admin, r1, r2, rb = _seed(tmp_path)
    monkeypatch.setattr(cv_mod, "get_runtime_settings", lambda: settings)

    bundle_calls: list[dict[str, Any]] = []
    orig_bundle = cv_mod.load_user_workspace_bundle

    def _spy_bundle(*args: Any, **kwargs: Any):
        bundle_calls.append(kwargs)
        return orig_bundle(*args, **kwargs)

    monkeypatch.setattr(cv_mod, "load_user_workspace_bundle", _spy_bundle)
    monkeypatch.setattr(
        cv_mod,
        "list_user_resumes",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("duplicate list_user_resumes")),
    )
    monkeypatch.setattr(
        cv_mod,
        "get_user_career_profile",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("duplicate profile read")),
    )

    for bad_pref in (True, rb, 999999):
        bundle_calls.clear()
        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.coach_view import render_coach_page
render_coach_page()
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = alice.id
        at.session_state["cl_coach_selected_resume_id"] = bad_pref
        at.run()
        assert len(at.exception) == 0
        assert len(bundle_calls) == 1
        assert bundle_calls[0]["only_successful_resume"] is True
        assert bundle_calls[0]["include_resume_text"] is False
        assert bundle_calls[0]["include_privacy_prefs"] is True
        assert bundle_calls[0]["include_interview_logs"] is True
        if bad_pref is True:
            assert bundle_calls[0]["preferred_resume_id"] is None
        # Fallback selects Alice's latest successful resume (r2), never Bob's (rb)
        assert at.session_state["cl_coach_selected_resume_id"] == r2
        assert at.session_state["cl_coach_selected_resume_id"] != rb

    # Valid explicit selection r1 is honored
    bundle_calls.clear()
    at_ok = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.coach_view import render_coach_page
render_coach_page()
""",
        default_timeout=25,
    )
    at_ok.session_state["careerlens_user_id"] = alice.id
    at_ok.session_state["cl_coach_selected_resume_id"] = r1
    at_ok.run()
    assert len(at_ok.exception) == 0
    assert len(bundle_calls) == 1
    assert bundle_calls[0]["preferred_resume_id"] == r1
    assert at_ok.session_state["cl_coach_selected_resume_id"] == r1

    # Standalone _build_workspace_context still works cleanly when called directly
    monkeypatch.setattr(cv_mod, "list_user_resumes", repos.list_user_resumes)
    monkeypatch.setattr(cv_mod, "get_user_career_profile", repos.get_user_career_profile)
    ctx = cv_mod._build_workspace_context(db_path, alice, selected_resume_id=r1)
    assert ctx["extracted_skills"]


def test_settings_and_saved_jobs_use_single_workspace_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings Profile & Notifications and Jobs Saved tab each use 1 bundle call."""
    import views.jobs_view as jv_mod
    import views.privacy_view as pv_mod

    _db_path, settings, alice, _bob, _admin, _r1, _r2, _rb = _seed(tmp_path)

    # Settings & Privacy: Profile & Notifications
    monkeypatch.setattr(pv_mod, "get_runtime_settings", lambda: settings)
    pv_bundles: list[dict[str, Any]] = []
    orig_pv_bundle = pv_mod.load_user_workspace_bundle

    def _spy_pv_bundle(*args: Any, **kwargs: Any):
        pv_bundles.append(kwargs)
        return orig_pv_bundle(*args, **kwargs)

    monkeypatch.setattr(pv_mod, "load_user_workspace_bundle", _spy_pv_bundle)
    at_set = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.privacy_view import render_settings_privacy_page
render_settings_privacy_page()
""",
        default_timeout=25,
    )
    at_set.session_state["careerlens_user_id"] = alice.id
    at_set.run()
    assert len(at_set.exception) == 0
    assert len(pv_bundles) == 1
    assert pv_bundles[0]["include_profile"] is True
    assert pv_bundles[0]["include_notifications"] is True
    rendered_md = "\n".join(str(m.value) for m in at_set.markdown)
    assert "Unread Notice" in rendered_md
    assert "Read Notice" in rendered_md

    # Jobs: Saved & Applied tracker fragment
    monkeypatch.setattr(jv_mod, "get_runtime_settings", lambda: settings)
    jv_bundles: list[dict[str, Any]] = []
    orig_jv_bundle = jv_mod.load_user_workspace_bundle

    def _spy_jv_bundle(*args: Any, **kwargs: Any):
        jv_bundles.append(kwargs)
        return orig_jv_bundle(*args, **kwargs)

    monkeypatch.setattr(jv_mod, "load_user_workspace_bundle", _spy_jv_bundle)
    at_saved = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_saved_jobs_page
render_saved_jobs_page()
""",
        default_timeout=25,
    )
    at_saved.session_state["careerlens_user_id"] = alice.id
    at_saved.run()
    assert len(at_saved.exception) == 0
    tracker_calls = [
        c for c in jv_bundles if c.get("include_applications") and c.get("include_saved_jobs")
    ]
    assert len(tracker_calls) == 1
    all_text = "\n".join(str(m.value) for m in at_saved.markdown)
    assert "Python Backend Intern" in all_text


def test_stage8_headings_and_skeletons_render_before_db_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internships hero+skeleton precede prune_expired_vacancies; Jobs/Roadmap/Interview show skeletons first."""
    import views.internships_view as inv_mod
    import views.interview_view as iv_mod
    import views.jobs_view as jv_mod
    import views.roadmap_view as rm_mod

    _db_path, settings, alice, _bob, _admin, _r1, _r2, _rb = _seed(tmp_path)

    def _assert_order(
        mod: Any,
        view_expr: str,
        heading_token: str,
        db_attr: str,
        expect_skeleton: bool = True,
    ) -> None:
        events: list[str] = []
        orig_md = mod.st.markdown
        orig_skel = mod.build_skeleton_cards_html
        orig_db = getattr(mod, db_attr)

        def _spy_md(body: Any, *args: Any, **kwargs: Any):
            if heading_token in str(body):
                events.append("HEADING")
            return orig_md(body, *args, **kwargs)

        def _spy_skel(*args: Any, **kwargs: Any):
            events.append("SKELETON")
            return orig_skel(*args, **kwargs)

        def _spy_db(*args: Any, **kwargs: Any):
            events.append("DB")
            return orig_db(*args, **kwargs)

        monkeypatch.setattr(mod, "get_runtime_settings", lambda: settings)
        monkeypatch.setattr(mod.st, "markdown", _spy_md)
        monkeypatch.setattr(mod, "build_skeleton_cards_html", _spy_skel)
        monkeypatch.setattr(mod, db_attr, _spy_db)

        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{view_expr}
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = alice.id
        at.run()
        monkeypatch.setattr(mod.st, "markdown", orig_md)
        monkeypatch.setattr(mod, "build_skeleton_cards_html", orig_skel)
        monkeypatch.setattr(mod, db_attr, orig_db)

        assert len(at.exception) == 0
        assert "HEADING" in events and "DB" in events
        assert events.index("HEADING") < events.index("DB")
        if expect_skeleton:
            assert "SKELETON" in events
            assert events.index("SKELETON") < events.index("DB")

    _assert_order(
        inv_mod,
        "from views.internships_view import render_internships_page\nrender_internships_page()",
        "Paid IT Internship Finder",
        "prune_expired_vacancies",
    )
    _assert_order(
        jv_mod,
        "from views.jobs_view import render_jobs_page\nrender_jobs_page()",
        "Indian IT Job Search",
        "prune_expired_vacancies",
    )
    _assert_order(
        rm_mod,
        "from views.roadmap_view import render_roadmap_page\nrender_roadmap_page()",
        "Learning Roadmap",
        "load_user_workspace_bundle",
    )
    _assert_order(
        iv_mod,
        "from views.interview_view import render_interview_page\nrender_interview_page()",
        "Interview",
        "load_user_workspace_bundle",
    )
