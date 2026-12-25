"""Stage 1 performance, cache-isolation, invalidation, and lazy-loading tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.db.connection import transaction
from careerlens.db.repositories import (
    upsert_user_career_profile,
)
from careerlens.db.schema import init_database
from careerlens.providers.manager import JobSearchOutcome
from careerlens.security.auth import register_user
from careerlens.ui.components import _read_css_cached, inject_global_styles
from careerlens.ui.runtime import (
    active_dataset_version_tag,
    clear_taxonomy_caches,
    load_active_dataset_cached,
    load_active_skills_cached,
    load_occupation_detail_cached,
    load_occupations_by_category_cached,
    load_taxonomy_counts_cached,
    load_taxonomy_quality_cached,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed_minimal_taxonomy(
    db_path: Path,
    *,
    version_tag: str,
    category_name: str,
    occupation_title: str,
    skill_label: str,
) -> int:
    """Create a minimal active dataset + category + occupation + skill in a temp SQLite DB."""
    init_database(db_path)
    with transaction(db_path) as conn:
        cur_ds = conn.execute(
            """
            INSERT INTO dataset_versions (
                dataset_name, source_name, source_url, license_name,
                version_tag, record_count, checksum_sha256, validation_status,
                validation_summary_json, ingested_at, activated_at
            )
            VALUES (
                ?, 'test_source', 'https://example.org', 'MIT',
                ?, 1, ?, 'active', '{}', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            );
            """,
            (f"DS-{version_tag}", version_tag, f"chk-{version_tag}"),
        )
        ds_id = int(cur_ds.lastrowid)

        cat_row = conn.execute(
            "SELECT id FROM it_categories ORDER BY display_order LIMIT 1;"
        ).fetchone()
        if cat_row is not None:
            cat_id = int(cat_row["id"])
        else:
            cur_cat = conn.execute(
                """
                INSERT INTO it_categories (name, slug, description, display_order)
                VALUES (?, ?, 'Test IT category', 1);
                """,
                (category_name, category_name.lower().replace(" ", "-")),
            )
            cat_id = int(cur_cat.lastrowid)

        cur_occ = conn.execute(
            """
            INSERT INTO occupations (
                dataset_version_id, occupation_code, isco_group, title,
                description, category_id, source_attribution, is_active
            )
            VALUES (?, ?, '2512', ?, 'Role description', ?, 'test_source', 1);
            """,
            (ds_id, f"code-{version_tag}", occupation_title, cat_id),
        )
        occ_id = int(cur_occ.lastrowid)

        cur_sk = conn.execute(
            """
            INSERT INTO skills (
                dataset_version_id, skill_code, preferred_label,
                skill_type, description, source_attribution
            )
            VALUES (?, ?, ?, 'knowledge', 'Skill desc', 'test_source');
            """,
            (ds_id, f"sk-{version_tag}", skill_label),
        )
        skill_id = int(cur_sk.lastrowid)

        conn.execute(
            """
            INSERT INTO occupation_skill_map (
                dataset_version_id, occupation_id, skill_id, relation_type
            )
            VALUES (?, ?, ?, 'essential');
            """,
            (ds_id, occ_id, skill_id),
        )
    return occ_id


def test_css_cache_reuses_content_and_invalidates_on_file_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """inject_global_styles caches styles.css reads and invalidates when mtime/size changes."""
    _read_css_cached.clear()
    css_file = tmp_path / "styles.css"
    css_file.write_text(".hero { color: #111; }", encoding="utf-8")

    read_calls = 0
    orig_read_text = Path.read_text

    def _counting_read(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal read_calls
        if self == css_file.resolve():
            read_calls += 1
        return orig_read_text(self, *args, **kwargs)

    rendered: list[str] = []
    monkeypatch.setattr(Path, "read_text", _counting_read)
    monkeypatch.setattr("careerlens.ui.components.st.markdown", lambda body, **_: rendered.append(body))

    inject_global_styles(css_file)
    inject_global_styles(css_file)
    assert read_calls == 1
    assert ".hero { color: #111; }" in rendered[0]

    # Modify file content (changes size & mtime) -> cache must miss and return updated CSS
    css_file.write_text(".hero { color: #222; padding: 12px; }", encoding="utf-8")
    inject_global_styles(css_file)
    assert read_calls == 2
    assert ".hero { color: #222; padding: 12px; }" in rendered[2]
    _read_css_cached.clear()


def test_taxonomy_cache_isolates_db_targets_and_invalidates_on_version_change(
    tmp_path: Path,
) -> None:
    """Taxonomy caches never cross-contaminate DB targets and invalidate on dataset version change."""
    clear_taxonomy_caches()
    db_a = tmp_path / "tax_a.db"
    db_b = tmp_path / "tax_b.db"
    occ_a = _seed_minimal_taxonomy(
        db_a,
        version_tag="v1.0",
        category_name="Cloud Engineering",
        occupation_title="Cloud Engineer A",
        skill_label="Terraform A",
    )
    occ_b = _seed_minimal_taxonomy(
        db_b,
        version_tag="v2.0",
        category_name="Data Science",
        occupation_title="Data Scientist B",
        skill_label="PyTorch B",
    )

    ds_a = load_active_dataset_cached(str(db_a))
    ds_b = load_active_dataset_cached(str(db_b))
    ver_a = active_dataset_version_tag(ds_a)
    ver_b = active_dataset_version_tag(ds_b)
    assert ver_a != ver_b

    # Strict isolation between DB A and DB B
    assert load_taxonomy_counts_cached(str(db_a), ver_a)["occupations"] == 1
    assert [o["title"] for o in load_occupations_by_category_cached(str(db_a), None, ver_a)] == [
        "Cloud Engineer A"
    ]
    assert [o["title"] for o in load_occupations_by_category_cached(str(db_b), None, ver_b)] == [
        "Data Scientist B"
    ]
    assert [s["preferred_label"] for s in load_active_skills_cached(str(db_a), ver_a)] == [
        "Terraform A"
    ]
    assert [s["preferred_label"] for s in load_active_skills_cached(str(db_b), ver_b)] == [
        "PyTorch B"
    ]
    assert load_occupation_detail_cached(str(db_a), occ_a, ver_a)["title"] == "Cloud Engineer A"
    assert load_occupation_detail_cached(str(db_b), occ_b, ver_b)["title"] == "Data Scientist B"
    assert load_taxonomy_quality_cached(str(db_a), ver_a)["occupations_count"] == 1

    # Simulate an in-place DB update: stale version key stays cached, new version key fetches fresh
    with transaction(db_a) as conn:
        conn.execute(
            "UPDATE occupations SET title = 'Cloud Engineer A2' WHERE id = ?;",
            (occ_a,),
        )
        conn.execute(
            "UPDATE skills SET preferred_label = 'Terraform A2' WHERE preferred_label = 'Terraform A';"
        )

    assert [o["title"] for o in load_occupations_by_category_cached(str(db_a), None, ver_a)] == [
        "Cloud Engineer A"
    ]
    assert [o["title"] for o in load_occupations_by_category_cached(str(db_a), None, "v1.1-new")] == [
        "Cloud Engineer A2"
    ]
    assert [s["preferred_label"] for s in load_active_skills_cached(str(db_a), "v1.1-new")] == [
        "Terraform A2"
    ]
    assert load_occupation_detail_cached(str(db_a), occ_a, "v1.1-new")["title"] == (
        "Cloud Engineer A2"
    )

    # Admin-style cache invalidation refreshes even the old version key
    clear_taxonomy_caches()
    assert [o["title"] for o in load_occupations_by_category_cached(str(db_a), None, ver_a)] == [
        "Cloud Engineer A2"
    ]
    clear_taxonomy_caches()


def test_internships_initial_load_skips_auto_fetch_and_explicit_search_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internships page never triggers external providers on initial load, only on Search click."""
    db_path = tmp_path / "intern_lazy.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="lazy_student",
        full_name="Lazy Student",
        email="lazy@example.in",
        password="StrongPassword!123",
        role="user",
    )

    calls: list[dict[str, Any]] = []

    import views.internships_view as iv_mod

    def _spy_search(**kwargs: Any) -> JobSearchOutcome:
        calls.append(kwargs)
        return JobSearchOutcome(
            status="live",
            status_message="Stubbed live search executed.",
            providers_queried=("unstop",),
            vacancies=(),
            cache_hit=False,
        )

    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={"CAREERLENS_DB_PATH": str(db_path), "CAREERLENS_ENV": "testing"},
    )
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setattr(iv_mod, "get_runtime_settings", lambda: settings)
    monkeypatch.setattr(iv_mod, "_run_live_internship_search", _spy_search)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.internships_view import render_internships_page
render_internships_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.run()

    assert len(at.exception) == 0
    assert len(calls) == 0
    info_text = "\n".join(str(i.value) for i in at.info)
    assert "Search Paid IT Internships" in info_text

    # Clicking explicit Search button MUST invoke live provider search once
    search_btn = next(b for b in at.button if b.key == "cl_if_search_btn")
    search_btn.click()
    at.run()
    # on_click sets pending flag; second rerun executes _run_live_internship_search & clears flag
    assert len(at.exception) == 0
    assert len(calls) == 1
    assert calls[0]["bypass_cache"] is False


def test_jobs_match_context_deduplicates_queries_and_isolates_users(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_build_candidate_match_context queries profile/resumes/extraction once and isolates users."""
    import views.jobs_view as jv_mod

    db_path = tmp_path / "jobs_dedup.db"
    init_database(db_path)

    user_a = register_user(
        db_path,
        username="user_alpha",
        full_name="User Alpha",
        email="alpha@example.in",
        password="StrongPassword!123",
        role="user",
    )
    user_b = register_user(
        db_path,
        username="user_beta",
        full_name="User Beta",
        email="beta@example.in",
        password="StrongPassword!123",
        role="user",
    )
    upsert_user_career_profile(
        db_path,
        actor=user_a,
        target_user_id=user_a.id,
        target_category_name=None,
        preferred_city="Bengaluru",
        remote_preference="hybrid",
        experience_level="student",
        weekly_study_hours=10,
        self_assessed_skills=["Python", "FastAPI"],
    )
    upsert_user_career_profile(
        db_path,
        actor=user_b,
        target_user_id=user_b.id,
        target_category_name=None,
        preferred_city="Hyderabad",
        remote_preference="remote",
        experience_level="fresher",
        weekly_study_hours=12,
        self_assessed_skills=["Kubernetes", "Terraform"],
    )

    counts = {"profile": 0, "resumes": 0, "extraction": 0}
    orig_profile = jv_mod.get_user_career_profile
    orig_resumes = jv_mod.list_user_resumes
    orig_ext = jv_mod.get_resume_extraction

    def _wrap_profile(*args: Any, **kwargs: Any) -> Any:
        counts["profile"] += 1
        return orig_profile(*args, **kwargs)

    def _wrap_resumes(*args: Any, **kwargs: Any) -> Any:
        counts["resumes"] += 1
        return orig_resumes(*args, **kwargs)

    def _wrap_ext(*args: Any, **kwargs: Any) -> Any:
        counts["extraction"] += 1
        return orig_ext(*args, **kwargs)

    monkeypatch.setattr(jv_mod, "get_user_career_profile", _wrap_profile)
    monkeypatch.setattr(jv_mod, "list_user_resumes", _wrap_resumes)
    monkeypatch.setattr(jv_mod, "get_resume_extraction", _wrap_ext)

    cand_a, meta_a = jv_mod._build_candidate_match_context(db_path, user_a)
    assert counts["profile"] == 1
    assert counts["resumes"] == 1
    assert counts["extraction"] == 0  # no resumes yet
    assert set(meta_a["skills"]) == {"Python", "FastAPI"}
    assert cand_a.preferred_cities == ("Bengaluru",)

    cand_b, meta_b = jv_mod._build_candidate_match_context(db_path, user_b)
    assert counts["profile"] == 2
    assert counts["resumes"] == 2
    assert set(meta_b["skills"]) == {"Kubernetes", "Terraform"}
    assert cand_b.preferred_cities == ("Hyderabad",)


def test_coach_workspace_context_reuses_provided_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Passing saved resumes into _build_workspace_context avoids a duplicate DB read."""
    import views.coach_view as cv_mod

    db_path = tmp_path / "coach_dedup.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="coach_student",
        full_name="Coach Student",
        email="coach@example.in",
        password="StrongPassword!123",
        role="user",
    )

    resume_calls = 0
    orig_list = cv_mod.list_user_resumes

    def _spy_list(*args: Any, **kwargs: Any) -> Any:
        nonlocal resume_calls
        resume_calls += 1
        return orig_list(*args, **kwargs)

    monkeypatch.setattr(cv_mod, "list_user_resumes", _spy_list)
    cv_mod._build_workspace_context(
        db_path,
        user,
        selected_resume_id=None,
        use_resume=True,
        include_profile=True,
        resumes=[],
    )
    assert resume_calls == 0
