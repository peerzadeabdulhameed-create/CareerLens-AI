"""Regression tests for safe uploaded_at timestamp handling in views/resume_view.py."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta, timezone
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
from careerlens.db.repositories import delete_user_resume, list_user_resumes
from careerlens.db.schema import init_database
from careerlens.nlp.matcher import CareerMatcher
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.auth import AuthorizationError, register_user
from views.resume_view import _format_uploaded_date, _format_uploaded_label


def _setup_resume_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "resume_ts.db"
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
    owner = register_user(
        db_path,
        username="res_owner",
        email="res.owner@example.in",
        full_name="Resume Owner",
        password="OwnerStrongPassword2026!",
        role="user",
        require_manual_approval=False,
    )
    other = register_user(
        db_path,
        username="res_other",
        email="res.other@example.in",
        full_name="Other User",
        password="OtherStrongPassword2026!",
        role="user",
        require_manual_approval=False,
    )
    return db_path, settings, owner, other


@pytest.mark.parametrize(
    ("raw_value", "expected_date", "expected_label"),
    [
        # Aware datetime in IST (+05:30) keeps its own local calendar date (2026-12-27, not shifted to 26th)
        (
            datetime(2026, 12, 27, 1, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            "2026-12-27",
            "Analyzed 27 Dec 2026",
        ),
        (datetime(2026, 12, 26, 20, 0, 0, tzinfo=UTC), "2026-12-26", "Analyzed 26 Dec 2026"),
        (datetime(2026, 5, 4, 9, 15, 0), "2026-05-04", "Analyzed 04 May 2026"),
        (date(2025, 11, 19), "2025-11-19", "Analyzed 19 Nov 2025"),
        ("2026-12-27T01:30:00+05:30", "2026-12-27", "Analyzed 27 Dec 2026"),
        ("2026-08-14T18:45:12Z", "2026-08-14", "Analyzed 14 Aug 2026"),
        ("2026-03-02", "2026-03-02", "Analyzed 02 Mar 2026"),
        ("2026-07-09 12:00:00", "2026-07-09", "Analyzed 09 Jul 2026"),
        (None, "Unknown date", "Analyzed"),
        ("", "Unknown date", "Analyzed"),
        ("not-a-timestamp", "Unknown date", "Analyzed"),
        (123456, "Unknown date", "Analyzed"),
    ],
)
def test_uploaded_at_formatters_handle_all_types_safely(
    raw_value: object, expected_date: str, expected_label: str
) -> None:
    assert _format_uploaded_date(raw_value) == expected_date
    assert _format_uploaded_label(raw_value) == expected_label


def test_resume_history_renders_mixed_timestamp_types_without_typeerror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate PostgreSQL datetime, date, ISO string, None, and missing uploaded_at keys."""
    db_path, settings, owner, _ = _setup_resume_env(tmp_path, monkeypatch)
    matcher = CareerMatcher.from_database(db_path)

    sample_resume_a = (
        b"Aarav Sharma\nBackend Software Engineer\nBengaluru, India\n\n"
        b"Summary: Backend developer with 2 years of experience building scalable REST APIs, "
        b"cloud microservices, and relational databases using Python, FastAPI, Django, "
        b"PostgreSQL, Docker, Kubernetes, Redis, Git, and Linux in agile engineering teams.\n\n"
        b"Experience:\nSoftware Engineer at Example Tech (2024-2026)\n"
        b"Designed SQL schemas, automated CI/CD pipelines, wrote unit tests with pytest, "
        b"and improved API latency by 35 percent across production services.\n"
    )
    sample_resume_b = (
        b"Priya Nair\nJava Microservices Developer\nPune, India\n\n"
        b"Summary: Full-stack engineer skilled in Java, Spring Boot, Microservices, PostgreSQL, "
        b"Kafka, Docker, AWS, REST APIs, unit testing, and Git version control with solid "
        b"computer science fundamentals and distributed systems experience.\n"
    )
    sample_resume_c = (
        b"Rohan Verma\nFrontend Engineer\nHyderabad, India\n\n"
        b"Summary: Frontend software engineer specializing in React, TypeScript, Next.js, HTML, "
        b"CSS, JavaScript, REST integration, responsive accessibility, Jest testing, and "
        b"modern web performance optimization for enterprise SaaS platforms.\n"
    )

    r1 = process_and_store_resume(
        db_path,
        settings.uploads_dir,
        actor=owner,
        filename="resume_dt.txt",
        content=sample_resume_a,
        matcher=matcher,
    )
    r2 = process_and_store_resume(
        db_path,
        settings.uploads_dir,
        actor=owner,
        filename="resume_date.txt",
        content=sample_resume_b,
        matcher=matcher,
    )
    r3 = process_and_store_resume(
        db_path,
        settings.uploads_dir,
        actor=owner,
        filename="resume_missing.txt",
        content=sample_resume_c,
        matcher=matcher,
    )
    assert r1.extraction_status == "success"
    assert r2.extraction_status == "success"
    assert r3.extraction_status == "success"

    ist_dt = datetime(2026, 12, 27, 2, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    real_rows = list_user_resumes(db_path, actor=owner, target_user_id=owner.id)
    by_id = {int(r["id"]): dict(r) for r in real_rows}
    patched_rows = [
        {**by_id[r1.resume_id], "uploaded_at": ist_dt},
        {**by_id[r2.resume_id], "uploaded_at": date(2026, 10, 5)},
        {k: v for k, v in by_id[r3.resume_id].items() if k != "uploaded_at"},
        {**by_id[r3.resume_id], "id": r3.resume_id + 1000, "original_filename": "resume_none.txt", "uploaded_at": None},
    ]

    # Patch bundle loader inside views.resume_view so history dropdown gets mixed types
    from careerlens.db import repositories as real_repos

    real_bundle = real_repos.load_user_workspace_bundle

    def _mixed_bundle(*args, **kwargs):
        data = real_bundle(*args, **kwargs)
        data["resumes"] = patched_rows
        return data

    with patch("views.resume_view.load_user_workspace_bundle", side_effect=_mixed_bundle):
        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.resume_view import render_resume_page
render_resume_page()
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = owner.id
        at.session_state["careerlens_session_portal"] = "user"
        at.session_state["careerlens_selected_resume_id"] = r1.resume_id
        at.run()

    assert not at.exception, f"Unexpected exception rendering resume history: {at.exception}"
    select_boxes = [sb for sb in at.selectbox if sb.label == "Active Resume"]
    assert len(select_boxes) == 1
    assert len(select_boxes[0].options) == 4
    md_text = " ".join(m.value for m in at.markdown)
    assert "resume_dt.txt" in md_text
    assert "Analyzed 27 Dec 2026" in md_text


def test_resume_upload_history_delete_and_access_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify upload, history listing, access isolation, and deletion end-to-end."""
    db_path, settings, owner, other = _setup_resume_env(tmp_path, monkeypatch)
    matcher = CareerMatcher.from_database(db_path)

    uploaded = process_and_store_resume(
        db_path,
        settings.uploads_dir,
        actor=owner,
        filename="my_resume.txt",
        content=(
            b"Meera Patel\nPython Backend Developer\nMumbai, India\n\n"
            b"Summary: Software engineer experienced with Python, Django, Flask, PostgreSQL, "
            b"REST APIs, Docker, Redis, Git, Linux, and automated testing with pytest.\n\n"
            b"Experience:\nBuilt internal analytics dashboards, optimized SQL queries, "
            b"and maintained cloud deployments on AWS with structured monitoring and logging.\n"
        ),
        matcher=matcher,
    )
    assert uploaded.extraction_status == "success"

    # Owner sees the uploaded resume in history and page renders without TypeError
    history = list_user_resumes(db_path, actor=owner, target_user_id=owner.id)
    assert len(history) == 1
    assert history[0]["original_filename"] == "my_resume.txt"

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.resume_view import render_resume_page
render_resume_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = owner.id
    at.session_state["careerlens_session_portal"] = "user"
    at.run()
    assert not at.exception
    assert "my_resume.txt" in " ".join(m.value for m in at.markdown)

    # Unauthorized user cannot list or delete owner's resume
    with pytest.raises(AuthorizationError):
        list_user_resumes(db_path, actor=other, target_user_id=owner.id)
    with pytest.raises(AuthorizationError):
        delete_user_resume(
            db_path, actor=other, resume_id=uploaded.resume_id, uploads_dir=settings.uploads_dir
        )

    # Owner can delete cleanly and history becomes empty
    assert delete_user_resume(
        db_path, actor=owner, resume_id=uploaded.resume_id, uploads_dir=settings.uploads_dir
    )
    assert list_user_resumes(db_path, actor=owner, target_user_id=owner.id) == []
