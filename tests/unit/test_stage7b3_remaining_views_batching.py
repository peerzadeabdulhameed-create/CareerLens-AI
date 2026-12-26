"""Stage 7-B3 tests: Jobs, Internships, Learning Roadmap & Resume batching, parity & security."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import careerlens.db.connection as db_conn
import careerlens.db.repositories as repos
import careerlens.providers.manager as mgr_mod
from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.manager import (
    get_internship_source_metrics,
    list_cached_vacancies,
    load_internship_pool_and_metrics,
)
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed(tmp_path: Path) -> tuple[Path, Any, Any, Any, int, int, int]:
    db_path = tmp_path / "s7b3.db"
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
        username="s7b3_alice",
        full_name="Alice Three",
        email="alice7b3@example.in",
        password="StrongPassword!123",
    )
    bob = register_user(
        db_path,
        username="s7b3_bob",
        full_name="Bob Three",
        email="bob7b3@example.in",
        password="StrongPassword!123",
    )
    r1 = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_1.txt",
        content=b"Alice Three\nSkills: Python, SQL, Git\nEducation: B.Tech CSE 2027\n",
    )
    r2 = process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice_2.txt",
        content=b"Alice Three\nSkills: Python, SQL, FastAPI, Docker, Linux\nEducation: B.Tech CSE 2027\n",
    )
    rb = process_and_store_resume(
        db_path,
        uploads,
        actor=bob,
        filename="bob_1.txt",
        content=b"Bob Three\nSkills: Java, Spring Boot\nEducation: B.Tech IT 2027\n",
    )
    return db_path, settings, alice, bob, int(r1.resume_id), int(r2.resume_id), int(rb.resume_id)


def test_load_internship_pool_and_metrics_parity_and_single_connection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One read-only system tx returns internship pool AND full-table metrics (incl. full-time)."""
    db_path, _settings, _alice, _bob, _r1, _r2, _rb = _seed(tmp_path)
    now = datetime.now(UTC)
    exp = (now + timedelta(days=10)).isoformat()
    fetched = now.isoformat()

    conn = sqlite3.connect(db_path)
    conn.executemany(
        """
        INSERT INTO job_vacancies (
            provider_name, external_job_id, title, company_name, location_raw,
            city, is_remote, employment_type, work_mode, redirect_url,
            description_snippet, compensation_status, safety_status, fee_status,
            availability_status, dedup_hash, raw_payload_hash, fetched_at, expires_at, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1);
        """,
        [
            (
                "greenhouse", "int-1", "Backend Intern", "Acme", "Bengaluru, India",
                "Bengaluru", 0, "internship", "onsite", "https://example.com/1",
                "Python internship", "confirmed_paid", "verified_official", "confirmed_no_fee",
                "active", "hash-1", "raw-1", fetched, exp,
            ),
            (
                "greenhouse", "ft-1", "Senior Engineer", "Acme", "Bengaluru, India",
                "Bengaluru", 0, "full-time", "onsite", "https://example.com/2",
                "Full time role", "not_disclosed", "verified_official", "confirmed_no_fee",
                "active", "hash-2", "raw-2", fetched, exp,
            ),
        ],
    )
    conn.commit()
    conn.close()

    exp_pool = list_cached_vacancies(db_path, employment_type="internship", limit=250)
    exp_metrics = get_internship_source_metrics(db_path)

    tx_count = 0
    seen_system_scope: list[bool] = []
    orig_tx = mgr_mod.transaction

    from contextlib import contextmanager

    @contextmanager
    def _spy_tx(target: Any, *, read_only: bool = False, context: Any = None, **kw: Any):
        nonlocal tx_count
        tx_count += 1
        assert read_only is True
        seen_system_scope.append(bool(context and context.system_scope))
        with orig_tx(target, read_only=read_only, context=context, **kw) as c:
            yield c

    monkeypatch.setattr(mgr_mod, "transaction", _spy_tx)
    pool, metrics = load_internship_pool_and_metrics(db_path, employment_type="internship", limit=250)

    assert tx_count == 1
    assert seen_system_scope == [True]
    assert [v.external_job_id for v in pool] == [v.external_job_id for v in exp_pool]
    assert len(pool) == 1
    assert metrics == exp_metrics
    assert metrics["greenhouse"]["total_count"] == 2  # includes full-time vacancy!
    assert metrics["greenhouse"]["intern_count"] == 1


def test_jobs_and_internships_batching_and_prune_separation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_build_candidate_match_context uses 1 bundle call; Jobs & Internships keep prune separate."""
    import views.internships_view as inv_mod
    import views.jobs_view as jv_mod

    db_path, settings, alice, bob, _r1, _r2, _rb = _seed(tmp_path)
    monkeypatch.setattr(jv_mod, "get_runtime_settings", lambda: settings)
    monkeypatch.setattr(inv_mod, "get_runtime_settings", lambda: settings)

    bundle_calls = 0
    orig_bundle = repos.load_user_workspace_bundle

    def _spy_bundle(*a: Any, **kw: Any) -> Any:
        nonlocal bundle_calls
        bundle_calls += 1
        return orig_bundle(*a, **kw)

    monkeypatch.setattr(jv_mod, "load_user_workspace_bundle", _spy_bundle)

    cand_a, meta_a = jv_mod._build_candidate_match_context(db_path, alice)
    assert bundle_calls == 1
    assert "FastAPI" in meta_a["skills"]
    assert "Java" not in meta_a["skills"]
    assert cand_a.confirmed_skills

    # Cross-user isolation
    _cand_b, meta_b = jv_mod._build_candidate_match_context(db_path, bob)
    assert bundle_calls == 2
    assert "Java" in meta_b["skills"]
    assert "FastAPI" not in meta_b["skills"]

    # Standalone _gather_candidate_skills fallback still works cleanly
    standalone_skills = jv_mod._gather_candidate_skills(db_path, alice)
    assert set(meta_a["skills"]) == set(standalone_skills)

    # Jobs page: 1 bundle call + 1 prune call
    bundle_calls = 0
    prune_calls = 0
    orig_prune_j = jv_mod.prune_expired_vacancies

    def _spy_prune_j(*a: Any, **kw: Any) -> Any:
        nonlocal prune_calls
        prune_calls += 1
        return orig_prune_j(*a, **kw)

    monkeypatch.setattr(jv_mod, "prune_expired_vacancies", _spy_prune_j)
    at_j = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.jobs_view import render_jobs_page
render_jobs_page()
""",
        default_timeout=25,
    )
    at_j.session_state["careerlens_user_id"] = alice.id
    at_j.run()
    assert len(at_j.exception) == 0
    assert bundle_calls == 1
    assert prune_calls == 1

    # Internships page: 1 bundle call + 1 prune + 1 combined pool/metrics call
    bundle_calls = 0
    prune_i = 0
    pool_calls = 0
    orig_prune_i = inv_mod.prune_expired_vacancies
    orig_pool = inv_mod.load_internship_pool_and_metrics

    def _spy_prune_i(*a: Any, **kw: Any) -> Any:
        nonlocal prune_i
        prune_i += 1
        return orig_prune_i(*a, **kw)

    def _spy_pool(*a: Any, **kw: Any) -> Any:
        nonlocal pool_calls
        pool_calls += 1
        return orig_pool(*a, **kw)

    monkeypatch.setattr(inv_mod, "prune_expired_vacancies", _spy_prune_i)
    monkeypatch.setattr(inv_mod, "load_internship_pool_and_metrics", _spy_pool)
    at_i = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.internships_view import render_internships_page
render_internships_page()
""",
        default_timeout=25,
    )
    at_i.session_state["careerlens_user_id"] = alice.id
    at_i.run()
    assert len(at_i.exception) == 0
    assert bundle_calls == 1
    assert prune_i == 1
    assert pool_calls == 1


def test_roadmap_and_resume_batching_states_and_foreign_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Roadmap & Resume use 1 bundle call, handle stale/foreign/bool IDs, empty & scanned resumes."""
    import views.resume_view as rv_mod
    import views.roadmap_view as rm_mod

    db_path, settings, alice, _bob, r1, r2, rb = _seed(tmp_path)
    monkeypatch.setattr(rm_mod, "get_runtime_settings", lambda: settings)
    monkeypatch.setattr(rv_mod, "get_runtime_settings", lambda: settings)

    # Roadmap: 1 bundle call, stale/foreign/bool fallback, vocab still deferred
    rm_calls = 0
    orig_rm = rm_mod.load_user_workspace_bundle

    def _spy_rm(*a: Any, **kw: Any) -> Any:
        nonlocal rm_calls
        rm_calls += 1
        return orig_rm(*a, **kw)

    monkeypatch.setattr(rm_mod, "load_user_workspace_bundle", _spy_rm)
    monkeypatch.setattr(
        rm_mod,
        "get_skill_vocabulary_cached",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Vocab must stay deferred")),
    )
    for bad_sel in (None, True, 999999, rb, r1):
        rm_calls = 0
        at_rm = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.roadmap_view import render_roadmap_page
render_roadmap_page()
""",
            default_timeout=25,
        )
        at_rm.session_state["careerlens_user_id"] = alice.id
        if bad_sel is not None:
            at_rm.session_state["careerlens_selected_resume_id"] = bad_sel
        at_rm.run()
        assert len(at_rm.exception) == 0
        assert rm_calls == 1

    # Resume & Skills: 1 bundle call, foreign/bool ID safely falls back to r2 and syncs session key
    rv_calls = 0
    orig_rv = rv_mod.load_user_workspace_bundle

    def _spy_rv(*a: Any, **kw: Any) -> Any:
        nonlocal rv_calls
        rv_calls += 1
        return orig_rv(*a, **kw)

    monkeypatch.setattr(rv_mod, "load_user_workspace_bundle", _spy_rv)
    for bad_sel in (True, 999999, rb):
        rv_calls = 0
        at_rv = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.resume_view import render_resume_page
render_resume_page()
""",
            default_timeout=25,
        )
        at_rv.session_state["careerlens_user_id"] = alice.id
        at_rv.session_state["careerlens_selected_resume_id"] = bad_sel
        at_rv.run()
        assert len(at_rv.exception) == 0
        assert rv_calls == 1
        assert at_rv.session_state["careerlens_selected_resume_id"] == r2

    # Empty-resume user clears stale selected ID cleanly
    empty_u = register_user(
        db_path,
        username="s7b3_empty",
        full_name="Empty Three",
        email="empty7b3@example.in",
        password="StrongPassword!123",
    )
    rv_calls = 0
    at_e = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.resume_view import render_resume_page
render_resume_page()
""",
        default_timeout=25,
    )
    at_e.session_state["careerlens_user_id"] = empty_u.id
    at_e.session_state["careerlens_selected_resume_id"] = r2
    at_e.run()
    assert len(at_e.exception) == 0
    assert rv_calls == 1
    assert "careerlens_selected_resume_id" not in at_e.session_state

    # Scanned/failed resume renders warning cleanly without crashing
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO resumes (
            user_id, original_filename, stored_filename, file_ext, mime_type,
            file_size_bytes, sha256_hash, extracted_text, word_count,
            extraction_status, extraction_warnings_json, uploaded_at
        ) VALUES (?, 'scan.pdf', 'scan.pdf', '.pdf', 'application/pdf', 100, 'sha-scan', '', 0, 'failed', '["No selectable text"]', '2026-12-26T00:00:00+00:00');
        """,
        (empty_u.id,),
    )
    conn.commit()
    conn.close()
    rv_calls = 0
    at_scan = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.resume_view import render_resume_page
render_resume_page()
""",
        default_timeout=25,
    )
    at_scan.session_state["careerlens_user_id"] = empty_u.id
    at_scan.run()
    assert len(at_scan.exception) == 0
    assert rv_calls == 1
    assert any("image-only / scanned" in w.value for w in at_scan.warning)
