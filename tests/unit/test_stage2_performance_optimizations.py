"""Stage 2 safe performance optimization tests (P1, P2, P3, P4, P6)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.connection import clear_table_columns_cache, get_table_columns, transaction
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.base import JobSearchQuery, NormalizedVacancy, ProviderSearchResponse
from careerlens.providers.manager import (
    JobSearchManager,
    get_vacancy_analytics_summary,
    get_vacancy_analytics_summary_cached,
    invalidate_vacancy_analytics_cache,
    prune_expired_vacancies,
)
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_vacancy(db_path: Path, *, ext_id: str, title: str, city: str, salary_min: float = 800000.0) -> None:
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )
    mgr = JobSearchManager(settings)
    vac = NormalizedVacancy(
        provider_name="adzuna",
        external_job_id=ext_id,
        dedup_hash=f"dedup-{ext_id}",
        title=title,
        company_name="Acme IT",
        location_raw=f"{city}, India",
        city=city,
        country="India",
        is_remote=False,
        work_mode="hybrid",
        employment_type="full-time",
        experience_tier="junior",
        description_snippet="Python FastAPI SQL developer role",
        required_skills=("Python", "FastAPI"),
        preferred_skills=("Docker",),
        salary_min=salary_min,
        salary_max=salary_min + 200000.0,
        salary_currency="INR",
        salary_period="annual",
        salary_verified=True,
        apply_url=f"https://example.in/jobs/{ext_id}",
        redirect_url=f"https://example.in/jobs/{ext_id}",
        valid_through="2099-12-31",
        raw_payload_hash=f"raw-{ext_id}",
    )
    q = JobSearchQuery(keywords="python", location=city, page=1, results_per_page=10)
    mgr._store_provider_response(
        db_path,
        "adzuna",
        q,
        ProviderSearchResponse(
            provider_name="adzuna",
            total_available=1,
            page=1,
            vacancies=(vac,),
            attribution_text="Test",
            attribution_url="https://example.in",
            http_status=200,
            latency_ms=5.0,
        ),
    )


def test_p1_vacancy_summary_single_pass_cached_isolation_and_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single-pass summary matches schema, isolates DBs, and invalidates on feed sync/prune."""
    invalidate_vacancy_analytics_cache()
    db_a = tmp_path / "vac_a.db"
    db_b = tmp_path / "vac_b.db"
    init_database(db_a)
    init_database(db_b)
    _seed_vacancy(db_a, ext_id="a1", title="Python Engineer", city="Bengaluru", salary_min=800000.0)
    _seed_vacancy(db_b, ext_id="b1", title="Java Engineer", city="Hyderabad", salary_min=1000000.0)

    # Confirm single-pass SQL uses exactly 1 execute call
    import careerlens.providers.manager as mgr_mod

    exec_count = 0
    orig_tx = mgr_mod.transaction

    class _CountingConn:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal exec_count
            exec_count += 1
            return self._inner.execute(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    from contextlib import contextmanager

    @contextmanager
    def _wrap_tx(*args: Any, **kwargs: Any):
        with orig_tx(*args, **kwargs) as conn:
            yield _CountingConn(conn)

    monkeypatch.setattr(mgr_mod, "transaction", _wrap_tx)

    sum_a = get_vacancy_analytics_summary_cached(db_a, reference_skills=("Python",))
    assert exec_count == 1
    assert sum_a["total_active_vacancies"] == 1
    assert sum_a["by_city"] == [{"city": "Bengaluru", "vacancy_count": 1}]
    assert sum_a["verified_salary_stats"]["min_inr"] == 800000.0
    assert sum_a["verified_salary_stats"]["max_inr"] == 1000000.0

    # Cached repeat hit -> 0 extra SQL calls
    sum_a2 = get_vacancy_analytics_summary_cached(db_a, reference_skills=("Python",))
    assert exec_count == 1
    assert sum_a2 == sum_a

    # Strict DB isolation: db_b returns its own data
    sum_b = get_vacancy_analytics_summary_cached(db_b, reference_skills=("Python",))
    assert exec_count == 2
    assert sum_b["by_city"] == [{"city": "Hyderabad", "vacancy_count": 1}]

    # Feed sync (_store_provider_response) invalidates cache automatically
    monkeypatch.setattr(mgr_mod, "transaction", orig_tx)
    _seed_vacancy(db_a, ext_id="a2", title="Backend Engineer", city="Pune", salary_min=900000.0)
    sum_a3 = get_vacancy_analytics_summary_cached(db_a, reference_skills=("Python",))
    assert sum_a3["total_active_vacancies"] == 2
    assert {r["city"] for r in sum_a3["by_city"]} == {"Bengaluru", "Pune"}

    # Pruning expired rows invalidates cache automatically
    with transaction(db_a) as conn:
        conn.execute(
            "UPDATE job_vacancies SET expires_at = '2000-01-01T00:00:00+00:00' WHERE external_job_id = 'a2';"
        )
    assert prune_expired_vacancies(db_a) == 1
    sum_a4 = get_vacancy_analytics_summary_cached(db_a, reference_skills=("Python",))
    assert sum_a4["total_active_vacancies"] == 1
    invalidate_vacancy_analytics_cache()


def test_p1_jobs_tabs_reuse_supplied_candidate_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Jobs sub-tabs reuse prebuilt candidate_context instead of re-querying DB."""
    import views.jobs_view as jv_mod

    db_path = tmp_path / "jobs_ctx.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="ctx_reuse_user",
        full_name="Context Reuse",
        email="ctxreuse@example.in",
        password="StrongPassword!123",
        role="user",
    )
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )
    cand_ctx = jv_mod._build_candidate_match_context(db_path, user)

    calls = 0

    def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return cand_ctx

    monkeypatch.setattr(jv_mod, "_build_candidate_match_context", _fail_if_called)
    monkeypatch.setattr(jv_mod, "get_runtime_settings", lambda: settings)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
import views.jobs_view as jv
from careerlens.security.auth import get_user_by_id
s = jv.get_runtime_settings()
u = get_user_by_id(jv.get_db_target(s), {user.id})
ctx = (jv.VacancyMatchInput(confirmed_skills=("Python",)), {{"profile": {{}}, "skills": ["Python"], "prof_years": 0.0, "exp_level": "student", "highest_edu": "", "top_roles": [], "pref_cats": [], "has_resume": False}})
jv._render_recommended_jobs_tab(settings=s, user=u, reference_skills=("Python",), candidate_context=ctx)
jv._render_internships_fresher_tab(settings=s, user=u, reference_skills=("Python",), candidate_context=ctx)
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.run()
    assert len(at.exception) == 0
    assert calls == 0


def test_p2_privacy_export_is_on_demand_and_user_scoped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """export_user_data runs only when Prepare JSON Export is clicked and ignores other users."""
    import views.privacy_view as pv_mod

    db_path = tmp_path / "priv_export.db"
    init_database(db_path)
    user_a = register_user(
        db_path,
        username="priv_a",
        full_name="Priv A",
        email="priva@example.in",
        password="StrongPassword!123",
        role="user",
    )
    user_b = register_user(
        db_path,
        username="priv_b",
        full_name="Priv B",
        email="privb@example.in",
        password="StrongPassword!123",
        role="user",
    )
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )

    export_calls = 0
    orig_export = pv_mod.export_user_data

    def _spy_export(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal export_calls
        export_calls += 1
        return orig_export(*args, **kwargs)

    monkeypatch.setattr(pv_mod, "export_user_data", _spy_export)
    monkeypatch.setattr(pv_mod, "get_runtime_settings", lambda: settings)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.privacy_view import render_privacy_page
render_privacy_page(show_hero=False)
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = user_a.id
    # Inject stale bundle owned by user_b -> must be ignored!
    at.session_state["_cl_privacy_export_bundle"] = {
        "user_id": user_b.id,
        "filename": "careerlens_export_priv_b.json",
        "data": b'{"user":{"username":"priv_b"}}',
    }
    at.run()
    assert len(at.exception) == 0
    assert export_calls == 0
    assert not any(
        "Download My Data" in str(el.proto) for el in at.get("download_button")
    )

    # Click explicit Prepare JSON Export button
    prep_btn = next(b for b in at.button if b.key == "cl_priv_prepare_export_btn")
    prep_btn.click()
    at.run()
    assert len(at.exception) == 0
    assert export_calls == 1
    bundle = at.session_state["_cl_privacy_export_bundle"]
    assert bundle["user_id"] == user_a.id
    payload = json.loads(bundle["data"].decode("utf-8"))
    assert payload["user"]["username"] == "priv_a"
    assert "password_hash" not in json.dumps(payload)


def test_p3_get_table_columns_caches_isolates_and_clears(tmp_path: Path) -> None:
    """get_table_columns caches per DB target, isolates databases, and clears on init_database."""
    clear_table_columns_cache()
    db_a = tmp_path / "cols_a.db"
    db_b = tmp_path / "cols_b.db"
    init_database(db_a)
    init_database(db_b)

    with transaction(db_a, read_only=True) as conn_a:
        cols_a = get_table_columns(conn_a, "occupations")
        assert "title" in cols_a
        assert "career_domain" in cols_a

    # Add a column directly in db_a; cached result should stay stale until cleared
    with sqlite3.connect(db_a) as raw_a:
        raw_a.execute("ALTER TABLE occupations ADD COLUMN test_extra_col TEXT;")
        raw_a.commit()

    with transaction(db_a, read_only=True) as conn_a:
        assert "test_extra_col" not in get_table_columns(conn_a, "occupations")

    # Separate DB target must never share cache entry
    with transaction(db_b, read_only=True) as conn_b:
        assert "test_extra_col" not in get_table_columns(conn_b, "occupations")

    # init_database clears cache cleanly so fresh schema columns are visible
    init_database(db_a)
    with transaction(db_a, read_only=True) as conn_a:
        assert "test_extra_col" in get_table_columns(conn_a, "occupations")
    clear_table_columns_cache()


def test_p4_get_runtime_settings_computes_secrets_fingerprint_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_runtime_settings computes secrets fingerprint once and forwards it to DB init."""
    import careerlens.ui.runtime as rt_mod

    db_path = tmp_path / "fp_once.db"
    init_database(db_path)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    calls = 0
    orig_fp = rt_mod.compute_runtime_secrets_fingerprint

    def _spy_fp(*args: Any, **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        return orig_fp(*args, **kwargs)

    monkeypatch.setattr(rt_mod, "compute_runtime_secrets_fingerprint", _spy_fp)
    rt_mod.get_runtime_settings()
    assert calls == 1


def test_p6_resume_view_defers_skill_vocabulary_on_normal_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resume & Skills never compiles the ESCO regex vocabulary during normal page viewing."""
    import views.resume_view as rv_mod

    db_path = tmp_path / "resume_lazy.db"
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
        username="lazy_cv_user",
        full_name="Lazy CV User",
        email="lazycv@example.in",
        password="StrongPassword!123",
        role="user",
    )
    process_and_store_resume(
        db_path,
        uploads,
        actor=user,
        filename="sample.txt",
        content=b"Lazy CV User\nSkills: Python, SQL, FastAPI, Docker\nEducation: B.Tech CSE\n",
    )

    vocab_calls = 0

    def _fail_vocab(*args: Any, **kwargs: Any) -> Any:
        nonlocal vocab_calls
        vocab_calls += 1
        raise AssertionError("get_skill_vocabulary_cached should be deferred on normal render")

    monkeypatch.setattr(rv_mod, "get_runtime_settings", lambda: settings)
    monkeypatch.setattr(rv_mod, "get_skill_vocabulary_cached", _fail_vocab)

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
    at.session_state["careerlens_user_id"] = user.id
    at.run()
    assert len(at.exception) == 0
    assert vocab_calls == 0
