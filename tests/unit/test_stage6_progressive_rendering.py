"""Stage 6 tests: Phase 1 immediate headings/skeletons & Phase 2 lazy tab execution."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import register_user
from careerlens.ui.components import build_skeleton_cards_html

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_env(tmp_path: Path) -> tuple[Path, Any, Any]:
    db_path = tmp_path / "s6.db"
    uploads = tmp_path / "uploads"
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
    user = register_user(
        db_path,
        username="s6_student",
        full_name="Stage Six User",
        email="s6@example.in",
        password="StrongPassword!123",
        role="user",
    )
    process_and_store_resume(
        db_path,
        uploads,
        actor=user,
        filename="s6.txt",
        content=b"Stage Six User\nSkills: Python, SQL, FastAPI, Docker, Git\nEducation: B.Tech CSE 2027\n",
    )
    return db_path, settings, user


def test_skeleton_helper_static_and_bounded() -> None:
    html_out = build_skeleton_cards_html(4)
    assert "cl-skeleton-grid" in html_out
    assert html_out.count("min-height:74px") == 4
    assert build_skeleton_cards_html(99).count("min-height:74px") == 6
    assert build_skeleton_cards_html(0).count("min-height:74px") == 1


def test_phase1_headings_render_before_nonessential_db_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dashboard, Analytics, Resume & Coach emit static heading before user data queries."""
    import views.analytics_view as av_mod
    import views.coach_view as cv_mod
    import views.dashboard_view as dv_mod
    import views.resume_view as rv_mod

    _db_path, settings, user = _seed_env(tmp_path)

    events: list[str] = []

    def _make_spy(mod: Any, attr: str, label: str) -> None:
        orig = getattr(mod, attr)

        def _wrapped(*args: Any, **kwargs: Any) -> Any:
            events.append(label)
            return orig(*args, **kwargs)

        monkeypatch.setattr(mod, attr, _wrapped)

    def _check_order(mod: Any, view_expr: str, heading_token: str, db_attr: str) -> None:
        events.clear()
        orig_md = mod.st.markdown

        def _spy_md(body: Any, *args: Any, **kwargs: Any) -> Any:
            if heading_token in str(body):
                events.append("HEADING")
            return orig_md(body, *args, **kwargs)

        monkeypatch.setattr(mod, "get_runtime_settings", lambda: settings)
        monkeypatch.setattr(mod.st, "markdown", _spy_md)
        _make_spy(mod, db_attr, "DB_READ")

        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{view_expr}
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = user.id
        at.run()
        assert len(at.exception) == 0
        assert "HEADING" in events and "DB_READ" in events
        assert events.index("HEADING") < events.index("DB_READ")
        monkeypatch.setattr(mod.st, "markdown", orig_md)

    _check_order(dv_mod, "from views.dashboard_view import render_dashboard_page\nrender_dashboard_page()", "Welcome back", "load_user_workspace_bundle")
    _check_order(av_mod, "from views.analytics_view import render_analytics_page\nrender_analytics_page()", "Career Analytics", "load_user_workspace_bundle")
    _check_order(rv_mod, "from views.resume_view import render_resume_page\nrender_resume_page()", "Resume & Skills", "load_user_workspace_bundle")
    _check_order(cv_mod, "from views.coach_view import render_coach_page\nrender_coach_page()", "cl-coach-page-marker", "load_user_workspace_bundle")


def test_phase2_lazy_tabs_execute_only_active_tab(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inactive tabs do not execute their DB queries or renderers across all 8 migrated views."""
    import views.explorer_view as ev_mod
    import views.internships_view as inv_mod
    import views.interview_view as iv_mod
    import views.jobs_view as jv_mod
    import views.privacy_view as pv_mod
    import views.recommendations_view as recv_mod
    import views.resume_view as rv_mod
    import views.roadmap_view as rm_mod

    _db_path, settings, user = _seed_env(tmp_path)

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Inactive tab must NOT execute during default tab render")

    for mod in (jv_mod, inv_mod, pv_mod, rm_mod, recv_mod, iv_mod, ev_mod, rv_mod):
        monkeypatch.setattr(mod, "get_runtime_settings", lambda: settings)

    # Jobs: only Search Jobs should run
    for fn in (
        "_render_recommended_jobs_tab",
        "_render_internships_fresher_tab",
        "_render_top_companies_tab",
        "_render_india_market_tab",
        "_render_application_tracker_fragment",
    ):
        monkeypatch.setattr(jv_mod, fn, _boom)

    # Internships: only Paid should run
    for fn in (
        "_render_top_companies_internships_section",
        "_render_government_portals_section",
        "_render_saved_internships_section",
    ):
        monkeypatch.setattr(inv_mod, fn, _boom)

    # Settings & Privacy: only Profile & Notifications should run (skips 2 duplicate auth calls)
    monkeypatch.setattr(pv_mod, "render_account_page", _boom)
    monkeypatch.setattr(pv_mod, "render_privacy_page", _boom)

    # Learning Roadmap: only Career Profile should run (defers ESCO regex vocab compile!)
    monkeypatch.setattr(rm_mod, "get_skill_vocabulary_cached", _boom)
    monkeypatch.setattr(rm_mod, "_render_roadmap_progress_section", _boom)
    monkeypatch.setattr(rm_mod, "_render_knowledge_graph_section", _boom)
    monkeypatch.setattr(rm_mod, "_render_structured_assessment_section", _boom)

    # Career & Skill Gap: only Ranked IT Recommendations should run
    monkeypatch.setattr(recv_mod, "_render_skill_gap_fragment", _boom)

    # Interview Prep: only AI Mock Interview should run
    for fn in (
        "_render_coding_practice_tab",
        "_render_question_bank_tab",
        "_render_performance_report_tab",
    ):
        monkeypatch.setattr(iv_mod, fn, _boom)

    # Data Explorer: only IT Occupations should run
    monkeypatch.setattr(ev_mod, "_render_skill_explorer_fragment", _boom)
    monkeypatch.setattr(ev_mod, "_render_quality_validation_fragment", _boom)

    # Resume & Skills: only Resume Overview should run
    for fn in ("_render_skills_tab", "_render_improve_tab", "_render_career_matches_tab"):
        monkeypatch.setattr(rv_mod, fn, _boom)

    cases = [
        "from views.jobs_view import render_jobs_page\nrender_jobs_page()",
        "from views.internships_view import render_internships_page\nrender_internships_page()",
        "from views.privacy_view import render_settings_privacy_page\nrender_settings_privacy_page()",
        "from views.roadmap_view import render_roadmap_page\nrender_roadmap_page()",
        "from views.recommendations_view import render_recommendations_page\nrender_recommendations_page()",
        "from views.interview_view import render_interview_page\nrender_interview_page()",
        "from views.explorer_view import render_explorer_page\nrender_explorer_page()",
        "from views.resume_view import render_resume_page\nrender_resume_page()",
    ]
    for code in cases:
        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{code}
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = user.id
        at.run()
        assert len(at.exception) == 0, f"Failed for {code}: {at.exception}"
